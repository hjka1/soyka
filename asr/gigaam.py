"""GigaAM (Сбер) в ONNX: v4 CTC, v4 RNN-T и Multilingual-v2 RNN-T.

Сборки моделей: ai-babai/gigaam-v4-onnx и ai-babai/gigaam-multilingual-v2-onnx на Hugging Face
(MIT), версии закреплены ниже. Скачиваются в models/ при первом выборе модели.

Время слов. Готовые клиенты сборок отдают только текст, а ролям нужно время каждого слова.
- CTC: модель выдаёт вероятности на каждый кадр (около 40 мс), кадр начала буквы виден прямо.
- RNN-T: граф *_advance.onnx делает жадный поиск целиком и кадры наружу не отдаёт. Поэтому
  тот же поиск повторён здесь на numpy по весам из этого графа (LSTM, pred, joint), и кадр
  каждого токена известен. На первом отрезке записи результат сверяется с самим графом.
Обе модели e2e: текст сразу с заглавными буквами, знаками препинания и цифрами.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path

import numpy as np

import status
from errors import SaysoError
from . import chunks
from .base import THREADS, Backend, Segment, Word, default_models

# (репозиторий, коммит, папка в models/). Коммит, а не метка: метку на Hugging Face можно передвинуть
V4 = ("ai-babai/gigaam-v4-onnx", "a965154a91ee8cdebacaf46e9fd3dffe1df5ef41", "gigaam-v4")  # метка v0.4.0
ML2 = ("ai-babai/gigaam-multilingual-v2-onnx", "0858990c9e9241023210a4f787c37e1998368f52", "gigaam-ml-v2")  # v0.3.1


def expected_hashes(dst: Path, files: list[str]) -> dict[str, str]:
    """sha256 файлов из списков самой сборки: manifest.json ("files") или SHA256SUMS рядом с файлом."""
    known: dict[str, str] = {}
    for folder in {str(Path(f).parent) for f in files}:
        base = dst / folder
        man = base / "manifest.json"
        if man.exists():
            for name, info in json.loads(man.read_text(encoding="utf-8")).get("files", {}).items():
                known[str(Path(folder) / name)] = info["sha256"]
        sums = base / "SHA256SUMS"
        if sums.exists():
            for line in sums.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    digest, name = line.split(maxsplit=1)
                    known[str(Path(folder) / name.lstrip("*"))] = digest
    return known


CHECKSUM_LISTS = ("manifest.json", "SHA256SUMS")


def fetch(source: tuple[str, str, str], files: list[str], models_dir: Path, title: str) -> Path:
    """Скачать недостающие файлы сборки в models/<папка>: сначала списки сумм сборки
    (manifest.json, SHA256SUMS), потом сами файлы со сверкой sha256 по этим спискам."""
    from .download import download, hf_url

    repo, rev, folder = source
    dst = models_dir / folder
    missing = [f for f in files if not (dst / f).exists()]
    if not missing:
        return dst
    status.say(f"Скачивание {title} в {dst} (один раз)...")
    lists = [f for f in missing if Path(f).name in CHECKSUM_LISTS]
    for f in lists:
        download(hf_url(repo, rev, f), dst / f)
    known = expected_hashes(dst, files)
    for f in missing:
        if f not in lists:
            want = known.get(str(Path(f)))
            if not want:  # без суммы файл не берём: список мог прийти обрезанным
                for g in lists:
                    (dst / g).unlink(missing_ok=True)
                raise SaysoError(f"{f}: нет в списке контрольных сумм сборки. Запустите ещё раз; "
                                 "если повторится, сборка модели поменялась и нужна проверка asr/gigaam.py")
            download(hf_url(repo, rev, f), dst / f, want)
    return dst


class OVInput:
    """Описание входа модели как у onnxruntime: имя и тип строкой ("tensor(float16)")."""
    TYPES = {"f16": "tensor(float16)", "f32": "tensor(float)", "i64": "tensor(int64)", "i32": "tensor(int32)"}

    def __init__(self, port):
        self.name = port.get_any_name()
        self.type = self.TYPES.get(port.get_element_type().get_type_name(), "tensor(float)")


def padded_length(t: int, bucket: int) -> int:
    """Длина, до которой дополняется вход: кратная bucket, не меньше t."""
    return bucket * max(1, -(-t // bucket))


class OVSession:
    """Модель на видеокарте Intel через OpenVINO с тем же run(), что у onnxruntime.

    Первый вход (кадры по времени) дополняется нулями до кратного BUCKET: видеокарта готовит
    модель под каждую новую длину входа заново, и на кусках разной длины энкодер считал 33 с
    на 144 с записи, а на кусках одной длины 2 с. Настоящую длину модель получает отдельным
    входом и дополнение не читает (нули и уровень тишины дают одинаковый выход), но сама длина
    входа немного меняет результат; на записи встречи с эталоном это не хуже: на процессоре WER
    17,8% с дополнением против 18,8% без. Подготовленная модель хранится в cache: первый запуск
    ~16 с, следующие ~3 с. Качество на Iris Xe хуже процессора – см. devices.INTEL_NOTE."""
    BUCKET = 2600  # кадров по 10 мс: кусок до 25 с плюс поля (asr/chunks.py)

    def __init__(self, path: Path, cache: Path):
        import openvino as ov

        cache.mkdir(parents=True, exist_ok=True)
        core = ov.Core()
        core.set_property({"CACHE_DIR": str(cache)})
        self.model = core.compile_model(str(path), "GPU", {"INFERENCE_PRECISION_HINT": "f16"})
        self.request = self.model.create_infer_request()
        self.inputs = [OVInput(i) for i in self.model.inputs]

    def get_inputs(self) -> list[OVInput]:
        return self.inputs

    def run(self, _outputs, feed: dict) -> list[np.ndarray]:
        feed = dict(feed)
        x = feed[self.inputs[0].name]
        t = x.shape[-1]
        size = padded_length(t, self.BUCKET)
        if size > t:
            feed[self.inputs[0].name] = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(0, size - t)])
        self.request.infer(feed)
        return [self.request.get_output_tensor(i).data.copy() for i in range(len(self.model.outputs))]


def session(path: Path, device: str, threads: int = THREADS, cache: Path | None = None):
    if device == "intel":
        return OVSession(path, cache or default_models() / "openvino-cache")
    import onnxruntime as ort

    providers = {"cpu": ["CPUExecutionProvider"],
                 "cuda": ["CUDAExecutionProvider", "CPUExecutionProvider"]}[device]
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.log_severity_level = 3  # без технических предупреждений оптимизатора графа в выводе
    opts.intra_op_num_threads = threads  # 0 = все ядра, медленнее, см. asr.base.THREADS
    return ort.InferenceSession(str(path), opts, providers=providers)


class GigaAMBackend(Backend):
    devices = ("cpu", "intel")  # на видеокарте – fp16-вариант модели той же сборки
    languages = ("auto", "ru", "en")  # язык в модель не передаётся: русский и английский она различает сама
    language_free = True

    def __init__(self, device: str = "cpu", models_dir: Path | None = None, model: str | None = None,
                 threads: int = THREADS):
        if model:
            raise SaysoError(f"Ключ --model только для Whisper, у {self.title} размер один")
        super().__init__(device, models_dir or default_models(), None, threads)
        self.cache = self.models_dir / "openvino-cache"
        status.say(f"Загрузка модели {self.title} в память...")
        self.load()

    def load(self) -> None:
        raise NotImplementedError

    SOURCE = V4
    SUBDIR = ""  # папка модели внутри папки сборки

    def files(self) -> list[str]:
        """Файлы сборки, нужные модели на self.device (пути от папки сборки)."""
        raise NotImplementedError

    @classmethod
    def _cpu_files(cls) -> list[str]:
        b = cls.__new__(cls)  # без скачивания и загрузки: только список
        b.device = "cpu"
        return b.files()

    @classmethod
    def folder(cls, models_dir: Path, model: str | None = None) -> Path:
        root = models_dir / cls.SOURCE[2]
        return root / cls.SUBDIR if cls.SUBDIR else root

    @classmethod
    def downloaded(cls, models_dir: Path, model: str | None = None) -> bool:
        root = models_dir / cls.SOURCE[2]
        return all((root / f).exists() for f in cls._cpu_files())

    @classmethod
    def fetch_files(cls, models_dir: Path, model: str | None = None) -> None:
        fetch(cls.SOURCE, cls._cpu_files(), models_dir, cls.title)

    def recognize_words(self, samples: np.ndarray, lang: str) -> list[Word]:
        """Кусок до 30 с -> слова со временем от начала куска."""
        raise NotImplementedError

    def recognize(self, samples: np.ndarray, lang: str, words: bool) -> list[Segment]:
        return chunks.to_segments(self.recognize_words(samples, lang))


# ---------- CTC ----------

def ctc_words(labels: np.ndarray, blank: int, tokens: dict[int, str], shift: float) -> list[Word]:
    """Жадный разбор CTC по кадрам -> слова. tokens: id -> символ, пробел разделяет слова.
    Начало слова: кадр его первой буквы; конец: последний кадр последней буквы или цифры + 1
    (знак препинания модель часто выдаёт уже в паузе, он не должен растягивать слово)."""
    found: list[list] = []  # [текст, первый кадр, последний кадр]
    cur = None
    prev = -1
    for t, k in enumerate(labels.tolist()):
        if k != blank:
            ch = tokens[k]
            if ch == " ":
                cur = None
            elif k != prev or cur is None:
                if cur is None:
                    cur = [ch, t, t]
                    found.append(cur)
                else:
                    cur[0] += ch
                    if ch.isalnum():
                        cur[2] = t
            elif ch.isalnum():
                cur[2] = t  # та же буква тянется на следующий кадр
        prev = k
    return [Word(s * shift, (e + 1) * shift, " " + txt) for txt, s, e in found]


class CTCBackend(GigaAMBackend):
    name = "gigaam-v4-ctc"
    title = "GigaAM v4 CTC"
    SUBDIR = "ctc-e2e"
    FILES = ["ctc-e2e/SHA256SUMS", "ctc-e2e/preprocessor.onnx", "ctc-e2e/tokens.txt", "ctc-e2e/LICENSE"]

    def model_file(self) -> str:
        return "model.int8.onnx" if self.device == "cpu" else "model.fp16.onnx"

    def files(self) -> list[str]:
        return self.FILES + [f"ctc-e2e/{self.model_file()}"]

    def load(self) -> None:
        d = fetch(self.SOURCE, self.files(), self.models_dir, self.title) / "ctc-e2e"
        self.front = session(d / "preprocessor.onnx", "cpu", self.threads)  # спектр быстрый, всегда на процессоре
        self.asr = session(d / self.model_file(), self.device, self.threads, self.cache)
        self.tokens, self.blank = {}, None
        for line in (d / "tokens.txt").read_text(encoding="utf-8").splitlines():
            tok, idx = line.rsplit(" ", 1)
            if tok == "<blk>":  # blank_id из метаданных модели, но у OpenVINO их не прочесть, а словарь общий
                self.blank = int(idx)
            self.tokens[int(idx)] = tok.replace("▁", " ")
        if self.blank is None:
            raise SaysoError(f"{self.title}: в tokens.txt нет <blk>, нужна проверка asr/gigaam.py")

    def recognize_words(self, samples: np.ndarray, lang: str) -> list[Word]:
        feats, flen = self.front.run(None, {"waveforms": samples[None, :],
                                            "waveform_lengths": np.array([samples.size], dtype=np.int64)})
        logp, elen = self.asr.run(None, {"features": feats, "feature_lengths": flen})
        n = int(elen[0])
        return ctc_words(logp[0, :n].argmax(-1), self.blank, self.tokens, samples.size / chunks.SR / max(n, 1))


# ---------- RNN-T ----------

def _sigmoid(x):
    return 1 / (1 + np.exp(-x))


class RNNTHead:
    """Жадный поиск RNN-T одной головы на numpy, повторяет граф *_advance.onnx.

    Как в графе: состояние предсказателя меняется только после выданного токена; за шаг
    смотрим окно из WINDOW кадров и берём первый кадр, где модель выдаёт не blank; на одном
    кадре не больше max_symbols токенов подряд, потом указатель сдвигается на кадр вперёд."""

    WINDOW = 8

    def __init__(self, w: dict[str, np.ndarray], blank: int, max_symbols: int = 10):
        self.Wih, self.Whh, self.b = w["w_ih"], w["w_hh"], w["b"]
        self.emb, self.Wp, self.bp, self.Wj, self.bj = w["emb"], w["w_pred"], w["b_pred"], w["w_joint"], w["b_joint"]
        self.blank, self.max_symbols = blank, max_symbols
        self.hidden = self.Whh.shape[1]

    def _lstm(self, x, h, c):
        i, f, g, o = np.split(self.Wih @ x + self.Whh @ h + self.b, 4)
        c = _sigmoid(f) * c + _sigmoid(i) * np.tanh(g)
        return _sigmoid(o) * np.tanh(c), c

    def decode(self, enc: np.ndarray) -> list[tuple[int, int]]:
        """enc [кадры, joint] (выход энкодера этой головы) -> [(токен, кадр)]."""
        zero = np.zeros(self.hidden, np.float32)
        h, c = self._lstm(np.zeros(self.Wih.shape[1], np.float32), zero, zero)
        pred = h @ self.Wp + self.bp
        out = []
        t, reps, n = 0, 0, len(enc)
        while t < n:
            win = enc[t:t + self.WINDOW]
            labels = (np.maximum(win + pred, 0) @ self.Wj + self.bj).argmax(-1)
            hit = np.flatnonzero(labels != self.blank)
            if hit.size == 0:
                t += len(win)
                reps = 0
                continue
            d = int(hit[0])
            t += d
            k = int(labels[d])
            out.append((k, t))
            reps = reps + 1 if d == 0 else 1
            h, c = self._lstm(self.emb[:, k], h, c)
            pred = h @ self.Wp + self.bp
            if reps >= self.max_symbols:
                t += 1
                reps = 0
        return out


def advance_weights(path: Path, heads: list[str]) -> tuple[dict[str, dict[str, np.ndarray]], list[int]]:
    """Веса голов из графа *_advance.onnx: {голова: {w_ih, w_hh, b, emb, w_pred, b_pred, w_joint, b_joint}}
    и blank каждой головы. Именованные веса узнаются по имени; безымянные матрицы экспорт
    кладёт по порядку: эмбеддинги голов, затем pred, затем joint (проверено сверкой с графом)."""
    import onnx
    from onnx import numpy_helper

    graph = onnx.load(str(path)).graph
    raw = {i.name: numpy_helper.to_array(i) for i in graph.initializer}
    # одинаковые веса экспорт склеивает: имя становится ссылкой Identity на другой массив
    # (у Multilingual-v2 так bias_ih_l0 указывает на bias_hh_l0 с теми же числами)
    for node in graph.node:
        if node.op_type == "Identity" and node.input[0] in raw:
            raw[node.output[0]] = raw[node.input[0]]
    unnamed = [raw[k] for k in sorted((k for k in raw if k.isdigit()), key=int)]
    nh = len(heads)
    if len(unnamed) != 3 * nh:
        raise SaysoError(f"Неожиданное устройство {path.name}: безымянных матриц {len(unnamed)}, ждали {3 * nh}")
    out = {}
    for i, hd in enumerate(heads):
        p = f"step.heads.{hd}."
        out[hd] = {
            "w_ih": raw[p + "decoder.lstm.weight_ih_l0"], "w_hh": raw[p + "decoder.lstm.weight_hh_l0"],
            "b": raw[p + "decoder.lstm.bias_ih_l0"] + raw[p + "decoder.lstm.bias_hh_l0"],
            "emb": unnamed[i], "w_pred": unnamed[nh + i], "b_pred": raw[p + "joint.pred.bias"],
            "w_joint": unnamed[2 * nh + i], "b_joint": raw[p + "joint.joint_net.1.bias"],
        }
    return out, [int(b) for b in raw["blank"].ravel()]


def sp_words(sp, found: list[tuple[int, int]], shift: float) -> list[Word]:
    """[(токен SentencePiece, кадр)] -> слова: токен с «▁» в начале открывает новое слово.
    Конец слова: кадр последнего токена с буквой или цифрой + 1 (не знака препинания)."""
    groups: list[list[tuple[int, int]]] = []
    for k, t in found:
        if not groups or sp.id_to_piece(k).startswith("▁"):
            groups.append([])
        groups[-1].append((k, t))
    words = []
    for g in groups:
        text = sp.decode([k for k, _ in g]).strip()
        if text:
            last = max((t for k, t in g if any(ch.isalnum() for ch in sp.id_to_piece(k))), default=g[-1][1])
            words.append(Word(g[0][1] * shift, (last + 1) * shift, " " + text))
    return words


class RNNTBackend(GigaAMBackend):
    name = "gigaam-v4-rnnt"
    title = "GigaAM v4 RNN-T"
    SOURCE = V4
    SUBDIR = "rnnt"
    PREFIX = "v4_rnnt"
    HEAD = "e2e"
    FP16 = "rnnt/fp16"  # папка fp16-варианта в сборке, для видеокарты

    @staticmethod
    def _in(folder: str, name: str) -> str:
        return f"{folder}/{name}" if folder else name

    def files(self) -> list[str]:
        p = self.PREFIX
        names = ["manifest.json", f"{p}_advance.onnx", f"{p}_mel.npz",
                 f"{p}_e2e_tokenizer.model", f"{p}_raw_tokenizer.model", "LICENSE"]
        return [self._in(self.SUBDIR, n) for n in names] + self.encoder_files()

    def encoder_files(self) -> list[str]:
        """Энкодер для выбранного устройства: INT8 на процессоре, fp16 на видеокарте (INT8 там в 6 раз медленнее
        процессора). Первым идёт список сумм своей папки, если она другая."""
        if self.device == "cpu":
            return [self._in(self.SUBDIR, f"{self.PREFIX}_encoder.int8.onnx")]
        return [self._in(self.FP16, "SHA256SUMS"), self._in(self.FP16, f"{self.PREFIX}_encoder.onnx")]  # в fp16/manifest.json сумм нет

    def preprocessor(self, d: Path) -> dict:
        return json.loads((d / "manifest.json").read_text(encoding="utf-8"))["preprocessor"]

    def load(self) -> None:
        import sentencepiece as spm

        root = fetch(self.SOURCE, self.files(), self.models_dir, self.title)
        d = root / self.SUBDIR if self.SUBDIR else root
        p = self.PREFIX
        manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        self.heads = manifest["head_order"]
        self.pre = self.preprocessor(d)
        with np.load(d / f"{p}_mel.npz") as m:
            self.window, self.fbank = m["window"], m["filterbank"]
        self.encoder = session(root / self.encoder_files()[-1], self.device, self.threads, self.cache)
        self.enc_inputs = self.encoder.get_inputs()
        self.advance = session(d / f"{p}_advance.onnx", "cpu", self.threads)  # только для сверки на первом отрезке
        weights, blanks = advance_weights(d / f"{p}_advance.onnx", self.heads)
        hi = self.heads.index(self.HEAD)
        self.head_index = hi
        self.decoder = RNNTHead(weights[self.HEAD], blanks[hi])
        self.sp = spm.SentencePieceProcessor(model_file=str(d / f"{p}_{self.HEAD}_tokenizer.model"))
        self.start()

    def start(self, lang: str | None = None) -> None:
        self.checked = False  # сверка с графом заново для каждой записи
        self.check_tries = 0

    def features(self, samples: np.ndarray) -> np.ndarray:
        win = self.pre["win_length"]
        if samples.size < win:
            samples = np.pad(samples, (0, win - samples.size))
        frames = np.lib.stride_tricks.sliding_window_view(samples, win)[:: self.pre["hop_length"]]
        spec = np.fft.rfft(frames * self.window, n=self.pre["n_fft"])
        mel = np.log(np.clip((spec.real ** 2 + spec.imag ** 2) @ self.fbank, 1e-9, 1e9))
        return mel.T[None, :, :].astype(np.float32)

    def encoder_feed(self, feats: np.ndarray, lang: str) -> dict:
        return {self.enc_inputs[0].name: feats,
                self.enc_inputs[1].name: np.array([feats.shape[-1]], dtype=np.int64)}

    def recognize_words(self, samples: np.ndarray, lang: str) -> list[Word]:
        feats = self.features(samples)
        lengths, projected = self.encoder.run(None, self.encoder_feed(feats, lang))
        n = int(lengths[0])
        found = self.decoder.decode(projected[self.head_index, 0, :n])
        if not self.checked:
            self.check(projected, lengths, found)
        return sp_words(self.sp, found, samples.size / chunks.SR / max(n, 1))

    CHECK_MIN_TOKENS = 20
    CHECK_TRIES = 3

    def check(self, projected, lengths, found) -> None:
        """Сверка поиска на numpy с графом модели на первом отрезке записи, где хватает токенов
        (на коротком одно расхождение в почти равном выборе дало бы ложную тревогу). Если
        за CHECK_TRIES отрезков такого не нашлось, сверка последнего без остановки при расхождении."""
        (tokens,) = self.advance.run(None, {"projected": projected, "lengths": lengths})
        row = tokens[:, self.head_index, 0]
        ref = row[row >= 0].tolist()
        got = [k for k, _ in found]
        self.check_tries += 1
        enough = len(ref) >= self.CHECK_MIN_TOKENS
        if not enough and self.check_tries < self.CHECK_TRIES:
            return
        self.checked = True
        if got == ref:
            return
        ratio = difflib.SequenceMatcher(a=ref, b=got, autojunk=False).ratio()
        if enough and ratio < 0.9:
            raise SaysoError(f"{self.title}: разбор токенов разошёлся с моделью (совпадение {ratio:.0%}). "
                             "Похоже, сборка модели поменялась; нужна проверка asr/gigaam.py")
        status.say(f"  {self.title}: на первом отрезке совпадение токенов с моделью {ratio:.1%} (почти равные варианты)")


class MultilingualBackend(RNNTBackend):
    name = "gigaam-ml-v2"
    title = "GigaAM Multilingual-v2"
    SOURCE = ML2
    SUBDIR = ""
    PREFIX = "multilingual_v2_rnnt"
    languages = ("auto", "ru", "en", "kk", "ky", "uz", "be", "fr", "es", "ba", "ka", "hy", "ro", "tk", "az", "tg",
                 "de", "it", "nl", "pl", "pt", "tt")
    language_free = False

    FP16 = "fp16"

    def files(self) -> list[str]:
        return super().files() + ["config.json"]

    def encoder_files(self) -> list[str]:
        files = super().encoder_files()
        if self.device != "cpu":  # веса fp16-энкодера лежат отдельным файлом рядом с ним
            files.insert(1, self._in(self.FP16, f"{self.PREFIX}_encoder.weights.bin"))
        return files

    def preprocessor(self, d: Path) -> dict:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))["cfg"]
        lang = cfg["language_conditioning"]
        # номера как в клиенте авторов сборки (multi_client.py): 0 = auto, дальше языки по порядку
        self.slots = {code: i for i, code in enumerate(["auto", *lang["languages"]])}
        if tuple(self.slots) != self.languages:
            raise SaysoError(f"{self.title}: список языков в сборке другой, нужна проверка asr/gigaam.py")
        self.num_slots = lang["num_slots"]
        return cfg["preprocessor"]

    @classmethod
    def check_lang(cls, lang: str) -> str:
        return super().check_lang({"kz": "kk"}.get(lang, lang))

    def encoder_feed(self, feats: np.ndarray, lang: str) -> dict:
        ftype = np.float16 if self.enc_inputs[0].type == "tensor(float16)" else np.float32
        vec = np.zeros((1, self.num_slots), dtype=np.float16 if self.enc_inputs[2].type == "tensor(float16)" else np.float32)
        vec[0, self.slots[lang]] = 1
        return {self.enc_inputs[0].name: feats.astype(ftype),
                self.enc_inputs[1].name: np.array([feats.shape[-1]], dtype=np.int64),
                self.enc_inputs[2].name: vec}
