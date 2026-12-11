"""Роли (кто говорил) и интонация поверх faster-whisper. Всё на CPU через onnxruntime, без torch.

Диаризация: sherpa-onnx (сегментация pyannote-3.0 int8 + эмбеддер TitaNet-small), число людей
определяется само: порог кластеризации, потом короткие "призраки" (< min_total с речи) уходят к
ближайшему голосу по эмбеддингу, потом почти одинаковые голоса (косинус >= sim) сливаются.
Слова Whisper получают спикера по наибольшему перекрытию во времени.
Интонация: SwiftF0 даёт F0 и громкость по кадрам; высота считается в полутонах от медианы
конкретного человека, контур по наклону последних 300 мс реплики.

Калибровка оператором: страница .review.html (см. review_template.html) и apply_review.py.
Голоса, подтверждённые оператором, лежат в voices/<Имя>.npy и подписывают людей в следующих
прогонах; пороги контура берутся из calibration/contour_thresholds.json, если он есть
(папки – places.py). Модели ролей скачиваются в models/diar при первой нужде.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf

import places
import status

EMB_MAX_SEC = 60  # ONNX TitaNet не принимает вход длиннее ~2 минут
# модели ролей из релизов sherpa-onnx: (адрес, sha256 скачанного файла); суммы сверены 2026-12-05
RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
SEG_ARCHIVE = (RELEASES + "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
               "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488")  # 7 МБ
EMB_FILE = (RELEASES + "speaker-recongition-models/nemo_en_titanet_small.onnx",  # опечатка в адресе у авторов
            "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e")  # 40 МБ
SEG_DIR = "sherpa-onnx-pyannote-segmentation-3-0"
GENERIC = re.compile(r"^Спикер \d+$")
DEFAULT_CONTOUR = {"k_hi": 8.0, "k_lo": 3.0, "end": 1.0}
# названия этапов для progress.Progress (transcribe.py строит из них список этапов)
STAGE_DIAR = "Разметка голосов"
STAGE_MERGE = "Уточнение голосов"
STAGE_PROSODY = "Интонация"
STAGES = [STAGE_DIAR, STAGE_MERGE, STAGE_PROSODY]


def stages(clusters: int = -1, with_prosody: bool = True) -> list[str]:
    """Этапы ролей: число людей известно – без уточнения голосов; один человек – и без разметки."""
    out = [] if clusters == 1 else [STAGE_DIAR] + ([STAGE_MERGE] if clusters < 0 else [])
    return out + ([STAGE_PROSODY] if with_prosody else [])


def ts(s: float) -> str:
    m, s = divmod(int(s), 60)
    h, m = divmod(m, 60)
    return f"{h:02}:{m:02}:{s:02}"


# ---------------------------------------------------------------- модели ролей
def seg_model(models_dir: Path | None = None) -> Path:
    """Сегментация pyannote 3.0 (int8): скачивается при первой нужде, из архива берётся только модель.
    Распаковка – во временную папку и потом на место: оборванная не оставит половину файла."""
    d = (models_dir or places.models()) / "diar"
    path = d / SEG_DIR / "model.int8.onnx"
    if not path.exists():
        import tarfile
        import tempfile

        from asr.download import download

        status.say(f"Скачивание модели разметки голосов (7 МБ) в {d}...")
        arc = download(SEG_ARCHIVE[0], d / (SEG_DIR + ".tar.bz2"), SEG_ARCHIVE[1])
        with tempfile.TemporaryDirectory(dir=d) as tmp, tarfile.open(arc, "r:bz2") as t:
            names = [f"{SEG_DIR}/LICENSE", f"{SEG_DIR}/model.int8.onnx"]  # модель последней: её наличие = готово
            t.extractall(tmp, members=[t.getmember(n) for n in names], filter="data")
            path.parent.mkdir(parents=True, exist_ok=True)
            for n in names:
                (Path(tmp) / n).replace(d / n)
        arc.unlink()
    return path


def emb_model(models_dir: Path | None = None) -> Path:
    """TitaNet-small: голос -> вектор из 192 чисел. Скачивается при первой нужде."""
    path = (models_dir or places.models()) / "diar" / "nemo_en_titanet_small.onnx"
    if not path.exists():
        from asr.download import download

        status.say(f"Скачивание модели голосов TitaNet (40 МБ) в {path.parent}...")
        download(EMB_FILE[0], path, EMB_FILE[1])
    return path


# ---------------------------------------------------------------- эмбеддинги голоса
def extractor(threads: int = 8, models_dir: Path | None = None):
    import sherpa_onnx

    return sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(emb_model(models_dir)), num_threads=threads))


def embed(ext, sr: int, chunks: list[np.ndarray]) -> np.ndarray:
    st = ext.create_stream()
    st.accept_waveform(sr, np.concatenate(chunks))
    st.input_finished()
    e = np.asarray(ext.compute(st), dtype=np.float32)
    return e / (np.linalg.norm(e) + 1e-9)


def span_embedding(ext, samples: np.ndarray, sr: int, spans: list[tuple[float, float]]) -> np.ndarray | None:
    """Один вектор голоса по отрезкам (start, end): самые длинные сначала, не больше EMB_MAX_SEC."""
    chunks, acc = [], 0.0
    for a, b in sorted(spans, key=lambda p: p[0] - p[1]):
        if b - a < 0.2:
            continue
        b = min(b, a + EMB_MAX_SEC - acc + 1.0)  # один длинный отрезок тоже не длиннее предела TitaNet
        chunks.append(samples[int(a * sr): int(b * sr)])
        acc += b - a
        if acc > EMB_MAX_SEC:
            break
    return embed(ext, sr, chunks) if acc >= 1.0 else None


def load_profiles() -> dict[str, np.ndarray]:
    """Имя -> матрица (n, d) эмбеддингов, подтверждённых оператором."""
    out = {}
    voices = places.voices()
    if voices.is_dir():
        for p in sorted(voices.glob("*.npy")):
            out[p.stem] = np.atleast_2d(np.load(p))
    return out


def list_profiles() -> list[tuple[str, int]]:
    """(имя, образцов голоса) сохранённых людей по алфавиту – для окна (стопка «Люди», настройки)."""
    voices = places.voices()
    if not voices.is_dir():
        return []
    out = []
    for p in sorted(voices.glob("*.npy"), key=lambda p: p.stem.lower()):
        try:
            out.append((p.stem, len(np.atleast_2d(np.load(p)))))
        except Exception:  # noqa: BLE001 – пустой или обрезанный .npy (EOFError и др.) не мешает остальным
            continue
    return out


def delete_profile(name: str) -> bool:
    """Удалить голос человека (окно спрашивает подтверждение). False – такого не было."""
    p = places.voices() / f"{name}.npy"
    if p.parent != places.voices() or not p.exists():  # имя с «..» или «/» – не из этой папки
        return False
    p.unlink()
    return True


def rename_profile(old: str, new: str) -> None:
    """Голос человека – под новым именем (сменили имя «Я»). Голоса не было – ничего не делать;
    под новым именем уже другой голос – FileExistsError (не смешивать двух людей)."""
    d = places.voices()
    src, dst = d / f"{old}.npy", d / f"{new}.npy"
    if src.parent != d or dst.parent != d or not src.exists():
        return
    if dst.exists() and old.lower() != new.lower():  # на Windows «анна» и «Анна» – один файл
        raise FileExistsError(new)
    src.rename(dst)


SAME_PERSON = 0.55  # ниже этого новый голос под старым именем считаем ошибкой и не сохраняем
REPEAT = 0.98  # выше – тот же образец ещё раз (запись распознали заново): не копить одинаковые


def learn_voice(name: str, emb: np.ndarray) -> str:
    """Пополнить профиль голоса образцом, если он похож на прежние и не повтор. -> что сделано."""
    old = load_profiles().get(name)
    if old is not None:
        score = float((old @ emb).max())
        if score < SAME_PERSON:
            return f"не похож на сохранённый (сходство {score:.2f}), не записан"
        if score > REPEAT:
            return "такой образец уже есть"
    return f"образцов {save_profile(name, emb)}"


def save_profile(name: str, emb: np.ndarray, keep: int = 8) -> int:
    places.voices().mkdir(parents=True, exist_ok=True)
    p = places.voices() / f"{name}.npy"
    old = np.atleast_2d(np.load(p)) if p.exists() else np.zeros((0, emb.shape[0]), dtype=np.float32)
    new = np.vstack([old, emb[None, :]])[-keep:]
    np.save(p, new)
    return len(new)


def match_profiles(refs: dict[int, np.ndarray], profiles: dict[str, np.ndarray], min_sim: float) -> dict[int, str]:
    """Жадное сопоставление спикер -> имя по лучшему косинусу; каждый не чаще одного раза."""
    cands = sorted(((float((prof @ e).max()), k, name) for k, e in refs.items() for name, prof in profiles.items()),
                   reverse=True)
    used_k, used_n, out = set(), set(), {}
    for score, k, name in cands:
        if score < min_sim:
            break
        if k in used_k or name in used_n:
            continue
        out[k] = name
        used_k.add(k)
        used_n.add(name)
    return out


# ---------------------------------------------------------------- диаризация
def diarize(samples: np.ndarray, sr: int, threads: int = 8, clusters: int = -1, threshold: float = 0.9,
            min_total: float = 15.0, sim: float = 0.8, progress=None, models_dir: Path | None = None) -> list[dict]:
    """progress: объект progress.Progress или None; получает этапы разметки и уточнения голосов.
    models_dir: папка моделей (по умолчанию из places.py)."""
    import sherpa_onnx

    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(seg_model(models_dir))),
            num_threads=threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(emb_model(models_dir)), num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=clusters, threshold=threshold),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    if progress:
        progress.stage(STAGE_DIAR)
        cb = lambda done, total: progress.update(done, total, f"фрагменты {done} / {total}")  # noqa: E731
        res = sd.process(samples, callback=cb).sort_by_start_time()
    else:
        res = sd.process(samples).sort_by_start_time()
    segs = [{"start": float(s.start), "end": float(s.end), "spk": int(s.speaker)} for s in res]
    if clusters < 0:
        if progress:
            progress.stage(STAGE_MERGE)
        segs = _merge_clusters(segs, samples, sr, threads, min_total, sim, progress, models_dir)
    return _renumber(segs)


def _renumber(segs):
    """Номера по порядку первого появления. Считаем только реплики от 1 с, чтобы обрывок
    на наложении голосов не выдвигал человека вперёд и не путал порядок для --names."""
    order = {}
    for s in sorted(segs, key=lambda s: s["start"]):
        if s["end"] - s["start"] >= 1.0:
            order.setdefault(s["spk"], len(order))
    for s in sorted(segs, key=lambda s: s["start"]):
        order.setdefault(s["spk"], len(order))
    for s in segs:
        s["spk"] = order[s["spk"]]
    return segs


def speaker_embeddings(ext, samples, sr, segs, keys=None) -> dict[int, np.ndarray]:
    keys = sorted({s["spk"] for s in segs}) if keys is None else keys
    out = {}
    for k in keys:
        e = span_embedding(ext, samples, sr, [(s["start"], s["end"]) for s in segs if s["spk"] == k])
        if e is not None:
            out[k] = e
    return out


def _merge_clusters(segs, samples, sr, threads, min_total, sim, progress=None, models_dir=None):
    total: dict[int, float] = {}
    for s in segs:
        total[s["spk"]] = total.get(s["spk"], 0.0) + s["end"] - s["start"]
    big = [k for k, v in total.items() if v >= min_total]
    if not big:
        return segs
    ext = extractor(threads, models_dir)
    ref = speaker_embeddings(ext, samples, sr, segs, big)

    # похожие крупные голоса -> один человек
    while len(big) > 1:
        score, a, b = max((float(ref[x] @ ref[y]), x, y) for i, x in enumerate(big) for y in big[i + 1:])
        if score < sim:
            break
        keep, drop = (a, b) if total[a] >= total[b] else (b, a)
        for s in segs:
            if s["spk"] == drop:
                s["spk"] = keep
        total[keep] += total.pop(drop)
        big.remove(drop)
        ref[keep] = speaker_embeddings(ext, samples, sr, segs, [keep])[keep]

    # призраки -> ближайший голос по эмбеддингу (совсем короткие: по времени)
    big_segs = [s for s in segs if s["spk"] in big]
    ghosts = [s for s in segs if s["spk"] not in big]
    for i, s in enumerate(ghosts, 1):
        if progress:
            progress.update(i, len(ghosts), f"короткие реплики {i} / {len(ghosts)}")
        if s["end"] - s["start"] >= 0.2:
            e = embed(ext, sr, [samples[int(s["start"] * sr): int(s["end"] * sr)]])
            s["spk"] = max(big, key=lambda k: float(e @ ref[k]))
        else:
            near = min(big_segs, key=lambda x: min(abs(x["start"] - s["start"]), abs(x["end"] - s["end"])))
            s["spk"] = near["spk"]
    return segs


# ---------------------------------------------------------------- запись диктофона: микрофон и звук компьютера
FRAME = 0.05  # с: шаг сравнения громкости дорожек
ME_SPEECH = 10.0  # с: столько речи в микрофоне – и голос пользователя пополняет его профиль


def _rms(x: np.ndarray, sr: int) -> np.ndarray:
    n = int(FRAME * sr)
    k = len(x) // n
    return np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1)) if k else np.zeros(0)


def has_speech(x: np.ndarray, sr: int, min_sec: float = 3.0) -> bool:
    """В дорожке есть заметный звук (громче −46 дБ) хотя бы min_sec секунд: звук компьютера не молчал
    всю запись. У звука компьютера своего шума нет, поэтому порог – один для всех."""
    return float((_rms(x, sr) > 0.005).sum()) * FRAME >= min_sec


def mic_words(words: list[dict], mic: np.ndarray, sys_: np.ndarray, sr: int) -> list[bool]:
    """Какие слова сказаны в микрофон, а не пришли из динамиков. Слово – пользователя, если в
    микрофоне звук, а в динамиках тишина, или микрофон намного громче, чем объясняет эхо: насколько
    тише динамики слышны в микрофоне, видно по самой записи (медиана, пока звучат динамики)."""
    if all("src" in w for w in words):  # текст на ходу: источник каждого слова известен, эхо уже убрано
        return [w["src"] == "mic" for w in words]
    m, s = _rms(mic, sr), _rms(sys_, sr)
    n = min(len(m), len(s))
    m, s = m[:n], s[:n]
    if not n:
        return [w.get("src") == "mic" for w in words]
    floor_m = max(1e-3, 3 * float(np.percentile(m, 10)))
    floor_s = max(1e-3, 3 * float(np.percentile(s, 10)))
    loud = s > floor_s
    echo = float(np.median(m[loud] / s[loud])) if loud.sum() >= 20 else 0.0
    me = (m > floor_m) & (~loud | (m > 3 * echo * s + floor_m))
    out = []
    for w in words:
        a = int(w["start"] / FRAME)
        b = max(a + 1, int(np.ceil(w["end"] / FRAME)))
        part = me[a:b]
        out.append(w["src"] == "mic" if "src" in w else bool(part.size) and float(part.mean()) >= 0.5)
    return out


def split_segments(words: list[dict], mic: np.ndarray, sys_: np.ndarray, sr: int, clusters: int, threshold: float,
                   threads: int, progress=None, models_dir: Path | None = None
                   ) -> tuple[list[dict], int | None, list[dict]]:
    """Отрезки говорящих записи с двух источников -> (отрезки, номер пользователя или None, слова
    с говорящим: слова микрофона – пользователя сразу, остальные – по отрезкам собеседников).
    Микрофон – пользователь (отрезки по его словам); остальные размечаются по голосу только в звуке
    компьютера: там чистые голоса собеседников. clusters – участников вместе с пользователем."""
    mine = mic_words(words, mic, sys_, sr)
    me_segs = [{"start": t["start"], "end": t["end"], "spk": 0}
               for t in to_turns([{**w, "spk": 0} for w, f in zip(words, mine) if f])]
    rest = [w for w, f in zip(words, mine) if not f]
    others = clusters - 1 if clusters > 0 else -1
    if not rest or others == 0:
        other_segs = []
        if rest:  # один участник, а слова из динамиков есть: всё равно его
            me_segs = [{"start": t["start"], "end": t["end"], "spk": 0} for t in to_turns([{**w, "spk": 0} for w in words])]
    elif others == 1:
        other_segs = [{"start": t["start"], "end": t["end"], "spk": 1} for t in to_turns([{**w, "spk": 1} for w in rest])]
    else:
        other_segs = [{**s, "spk": s["spk"] + 1}
                      for s in diarize(sys_, sr, threads, others, threshold, progress=progress, models_dir=models_dir)]
        if not other_segs:  # разметка ничего не нашла: собеседники – один человек
            other_segs = [{"start": t["start"], "end": t["end"], "spk": 1} for t in to_turns([{**w, "spk": 1} for w in rest])]
    segs = me_segs + other_segs
    if not segs:
        return segs, None, []
    if not other_segs:
        mine = [True] * len(words)
    # слова собеседника – только собеседникам: «ближайший отрезок» не должен отдать их пользователю
    theirs = iter(assign_words([w for w, f in zip(words, mine) if not f], other_segs) if other_segs else [])
    labeled = [{**w, "spk": 0, "sure": True} if f else next(theirs) for w, f in zip(words, mine)]
    # номера подряд по первому появлению; пользователь – свой номер
    order = {}
    for s in sorted(segs, key=lambda s: s["start"]):
        order.setdefault(s["spk"], len(order))
    for s in segs:
        s["spk"] = order[s["spk"]]
    for w in labeled:
        w["spk"] = order[w["spk"]]
    return segs, (order[0] if me_segs else None), labeled


# ---------------------------------------------------------------- слова -> спикеры -> реплики
def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def hint_names(segs: list[dict], hints: list[tuple[float, float, str, bool]], skip: int | None = None
               ) -> dict[int, tuple[str, bool]]:
    """Имена с ходу (текст на ходу: (с, по, имя, дал ли пользователь)) -> говорящим разметки: имя
    достаётся говорящему, с кем больше всего пересекается по времени, если это больше половины его
    подписанного времени; каждое имя – одному. skip – пользователь (известен по микрофону)."""
    ov: dict[tuple[int, str], float] = {}
    tot: dict[int, float] = {}
    user: dict[str, bool] = {}
    for a, b, name, by_user in hints:
        user[name] = user.get(name, False) or by_user
    for s in segs:
        if s["spk"] == skip:
            continue
        for a, b, name, _ in hints:
            o = _overlap(s["start"], s["end"], a, b)
            if o > 0:
                ov[(s["spk"], name)] = ov.get((s["spk"], name), 0.0) + o
                tot[s["spk"]] = tot.get(s["spk"], 0.0) + o
    out: dict[int, tuple[str, bool]] = {}
    used = set()
    for (k, name), o in sorted(ov.items(), key=lambda x: -x[1]):
        if k in out or name in used or o < 0.5 * tot[k]:
            continue
        out[k] = (name, user[name])
        used.add(name)
    return out


def assign_words(words: list[dict], segs: list[dict]) -> list[dict]:
    if not segs:  # некому отдать слова: один говорящий
        return [{**w, "spk": 0, "sure": False} for w in words]
    out = []
    for w in words:
        score: dict[int, float] = {}
        for s in segs:
            o = _overlap(w["start"], w["end"], s["start"], s["end"])
            if o > 0:
                score[s["spk"]] = score.get(s["spk"], 0.0) + o
        if score:
            spk, sure = max(score, key=score.get), len(score) == 1
        else:
            mid = (w["start"] + w["end"]) / 2
            s = min(segs, key=lambda s: min(abs(s["start"] - mid), abs(s["end"] - mid)))
            spk, sure = s["spk"], False
        out.append({**w, "spk": spk, "sure": sure})
    # одиночное слово чужого спикера между словами одного человека считаем ошибкой границы
    for i in range(1, len(out) - 1):
        if out[i - 1]["spk"] == out[i + 1]["spk"] != out[i]["spk"]:
            out[i]["spk"], out[i]["sure"] = out[i - 1]["spk"], False
    return out


def to_turns(words: list[dict], max_gap: float = 1.0) -> list[dict]:
    turns: list[dict] = []
    for w in words:
        if turns and turns[-1]["spk"] == w["spk"] and w["start"] - turns[-1]["end"] <= max_gap:
            turns[-1]["end"] = w["end"]
            turns[-1]["words"].append(w)
        else:
            turns.append({"spk": w["spk"], "start": w["start"], "end": w["end"], "words": [w]})
    return turns


# ---------------------------------------------------------------- интонация
def contour_thresholds() -> dict:
    p = places.calibration() / "contour_thresholds.json"
    if p.exists():
        return {**DEFAULT_CONTOUR, **json.loads(p.read_text(encoding="utf-8"))}
    return dict(DEFAULT_CONTOUR)


def contour_label(k: float, end: float, th: dict | None = None) -> str:
    th = th or contour_thresholds()
    if k > th["k_hi"] or (k > th["k_lo"] and end > th["end"]):
        return "подъём"
    if k < -th["k_hi"] or (k < -th["k_lo"] and end < -th["end"]):
        return "падение"
    return "ровно"


def _plain(tr: dict) -> None:
    """Поля интонации реплики пустыми (интонацию не считали или голоса мало), паузы – по словам."""
    tr.update(semi_mean=None, semi_range=None, final_slope=None, final_end=None, loud_z=None, contour="?")
    ws = tr["words"]
    tr["pauses"] = sum(1 for i in range(len(ws) - 1) if ws[i + 1]["start"] - ws[i]["end"] > 0.25)


def prosody(samples: np.ndarray, sr: int, turns: list[dict], threads: int = 8) -> dict:
    from swift_f0 import SwiftF0

    r = SwiftF0(threads=threads).detect(samples, sr, fmin=60, fmax=500)
    t, f0, loud = np.asarray(r.timestamps), np.asarray(r.pitch_hz), np.asarray(r.loudness_db)
    voiced = np.asarray(r.confidence) >= 0.5
    th = contour_thresholds()

    masks: dict[int, list] = {}
    for tr in turns:
        m = (t >= tr["start"]) & (t <= tr["end"]) & voiced
        tr["_m"] = m
        masks.setdefault(tr["spk"], []).append(m)
    base = {}
    for spk, ms in masks.items():
        m = np.logical_or.reduce(ms)
        base[spk] = None if m.sum() < 10 else {
            "f0_med": float(np.median(f0[m])), "loud_med": float(np.median(loud[m])),
            "loud_sd": float(np.std(loud[m]) + 1e-6)}

    for tr in turns:
        m, b = tr.pop("_m"), base.get(tr["spk"])
        _plain(tr)
        if b is None or m.sum() < 5:
            continue
        semi = 12 * np.log2(f0[m] / b["f0_med"])
        tr["semi_mean"] = float(semi.mean())
        tr["semi_range"] = float(np.percentile(semi, 95) - np.percentile(semi, 5))
        tr["loud_z"] = float((loud[m].mean() - b["loud_med"]) / b["loud_sd"])
        tt = t[m]
        tail = tt >= tt[-1] - 0.3
        if tail.sum() >= 3:
            k = float(np.polyfit(tt[tail], semi[tail], 1)[0])  # полутоны в секунду
            end = float(semi[tail].mean())
            tr["final_slope"], tr["final_end"] = k, end
            tr["contour"] = contour_label(k, end, th)
    return base


# ---------------------------------------------------------------- вывод
def render(turns: list[dict], base: dict, names: list[str], title: str) -> tuple[str, str]:
    """Возвращает (speakers.txt, prosody.md)."""
    label = lambda k: names[k] if k < len(names) else f"Спикер {k + 1}"  # noqa: E731
    total: dict[int, float] = {}
    for tr in turns:
        total[tr["spk"]] = total.get(tr["spk"], 0.0) + tr["end"] - tr["start"]

    head = [f"# {title}", ""]
    for k in sorted(total):
        b = base.get(k)
        extra = f", голос {b['f0_med']:.0f} Гц" if b else ""
        head.append(f"- {label(k)}: {ts(total[k])} речи{extra}")

    txt = []
    for tr in turns:
        text = "".join(w["word"] for w in tr["words"]).strip()
        txt.append(f"[{ts(tr['start'])}] {label(tr['spk'])}: {text}")

    md = head + ["", "Контур: движение тона в последних 300 мс реплики. Высота: средняя высота реплики в полутонах "
                 "от медианы этого человека. Громкость: z-оценка относительно его нормы. Знак ? у имени: "
                 "столько слов на границе смены говорящего привязаны неуверенно.", "",
                 "| время | кто | контур | наклон, пт/с | высота, пт | громк. z | паузы | текст |",
                 "|---|---|---|---|---|---|---|---|"]
    for tr in turns:
        text = "".join(w["word"] for w in tr["words"]).strip().replace("|", "/")
        unsure = sum(1 for w in tr["words"] if not w.get("sure", True))
        who = label(tr["spk"]) + (f" ({unsure}?)" if unsure else "")
        f = lambda v, fmt="{:+.1f}": fmt.format(v) if v is not None else ""  # noqa: E731
        md.append(f"| {ts(tr['start'])} | {who} | {tr['contour']} | {f(tr['final_slope'])} | "
                  f"{f(tr['semi_mean'])} | {f(tr['loud_z'])} | {tr['pauses']} | {text} |")
    return "\n".join(head + ["", *txt]) + "\n", "\n".join(md) + "\n"


def export(turns: list[dict], base: dict, names: list[str], title: str, media: str, params: dict | None = None,
           stem: str = "") -> dict:
    """Данные для страницы правок, apply_review.py и bench_quality.py.
    stem: основа имён файлов результата (встреча.<модель>, см. results.py), с ней страница сохраняет .review.json."""
    n = max([tr["spk"] for tr in turns] + [len(names) - 1]) + 1
    speakers = []
    for k in range(n):
        b = base.get(k)
        speakers.append({"name": names[k] if k < len(names) else f"Спикер {k + 1}",
                         "f0": round(b["f0_med"]) if b else None})
    rnd = lambda v, d=2: None if v is None else round(v, d)  # noqa: E731
    out_turns = []
    for tr in turns:
        out_turns.append({
            "spk": tr["spk"], "start": rnd(tr["start"]), "end": rnd(tr["end"]),
            "contour": tr["contour"], "slope": rnd(tr["final_slope"], 1), "end_semi": rnd(tr["final_end"]),
            "semi": rnd(tr["semi_mean"], 1), "loud_z": rnd(tr["loud_z"]), "pauses": tr["pauses"],
            "contour_fix": None, "note": "",
            "words": [{"w": w["word"], "s": rnd(w["start"]), "e": rnd(w["end"]), "sure": bool(w.get("sure", True))}
                      for w in tr["words"]],
        })
    data = {"title": title, "media": media, "version": 1, "params": params or {}, "speakers": speakers,
            "turns": out_turns}
    if stem:
        data["stem"] = stem
    return data


def import_turns(data: dict) -> tuple[list[dict], dict, list[str]]:
    """Обратно из review.json: (turns для render, base, names). Правки оператора уже учтены."""
    turns = []
    for tr in data["turns"]:
        if not tr["words"]:
            continue
        words = [{"word": w["w"], "start": w["s"], "end": w["e"], "sure": w.get("sure", True)} for w in tr["words"]]
        turns.append({"spk": tr["spk"], "start": words[0]["start"], "end": words[-1]["end"], "words": words,
                      "contour": tr.get("contour_fix") or tr.get("contour", "?"),
                      "final_slope": tr.get("slope"), "final_end": tr.get("end_semi"), "semi_mean": tr.get("semi"),
                      "loud_z": tr.get("loud_z"), "pauses": tr.get("pauses", 0)})
    base = {k: ({"f0_med": s["f0"]} if s.get("f0") else None) for k, s in enumerate(data["speakers"])}
    names = [s["name"].strip() or f"Спикер {k + 1}" for k, s in enumerate(data["speakers"])]
    return turns, base, names


def review_html(data: dict) -> str:
    """Страница правок для браузера: шаблон + общий редактор (ui/review.js и .css) + данные – одним файлом."""
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    ui = places.resource("ui")
    return (places.resource("review_template.html").read_text(encoding="utf-8")
            .replace("/*REVIEW_CSS*/", (ui / "review.css").read_text(encoding="utf-8"), 1)
            .replace("/*REVIEW_JS*/", (ui / "review.js").read_text(encoding="utf-8").replace("</", "<\\/"), 1)
            .replace("/*DATA*/null", blob, 1))


def run(wav: Path, words: list[dict], names: list[str], title: str, threads: int = 8, clusters: int = -1,
        threshold: float = 0.9, media: str = "", voice_sim: float = 0.6, params: dict | None = None,
        progress=None, stem: str = "", models_dir: Path | None = None, people: list[str] | None = None,
        with_prosody: bool = True, split: tuple[Path, Path, str] | None = None,
        hints: list[tuple[float, float, str, bool]] | None = None) -> dict:
    """Полный проход: wav 16 кГц моно + слова с временем (от любой модели asr/) -> {"txt", "md", "html", "data", "n", "named"}.
    names (--names) – имена по порядку появления. Без них имена берутся из voices/ по сходству голоса
    (>= voice_sim); people – кто есть на записи (отмечены в окне): голоса сравниваются только с ними,
    а один человек при одном участнике без сохранённого голоса подписывается сразу (голос есть –
    сверяется, как у всех: на записи может оказаться другой; тогда «Спикер 1»).
    with_prosody=False – без интонации: контуры «?», .prosody.md не нужен (md всё равно строится).
    progress: объект progress.Progress или None.
    split – запись диктофона с двух источников: (дорожка микрофона, дорожка звука компьютера, имя
    пользователя) в wav 16 кГц; сказанное в микрофон – пользователя, остальные – по голосу (split_segments).
    Тогда в ответе и "me_emb" – отпечаток голоса пользователя с микрофона (None – речи мало).
    hints – имена участников с текста на ходу (hint_names): важнее сходства с сохранёнными голосами;
    в ответе "learn" – {имя: отпечаток} тех, кого назвал пользователь: их голос пополнит профиль."""
    import time

    samples, sr = sf.read(str(wav), dtype="float32")
    t0 = time.time()
    me_id, me_emb, voice = None, None, samples  # voice – где сравнивать голоса с сохранёнными
    if split:
        mic, _ = sf.read(str(split[0]), dtype="float32")
        voice, _ = sf.read(str(split[1]), dtype="float32")
        if not has_speech(voice, sr):  # динамики молчали (встреча в комнате): обычная разметка голосов
            split, voice = None, samples
    if split:
        segs, me_id, labeled = split_segments(words, mic, voice, sr, clusters, threshold, threads, progress, models_dir)
    elif clusters == 1:  # один человек: размечать голоса незачем, речь – его (отрезки по словам, без тишины)
        segs = [{"start": t["start"], "end": t["end"], "spk": 0} for t in to_turns([{**w, "spk": 0} for w in words])]
    else:
        segs = diarize(samples, sr, threads, clusters, threshold, progress=progress, models_dir=models_dir)
    if not segs and words:  # короткая запись: разметке голосов не за что зацепиться – говорил один
        segs = [{"start": t["start"], "end": t["end"], "spk": 0} for t in to_turns([{**w, "spk": 0} for w in words])]
    t_diar = time.time() - t0
    n = len({s["spk"] for s in segs})
    named = {}
    people = [p.strip() for p in (people or []) if p.strip()]
    saved = load_profiles()
    marked = {p.lower() for p in people}  # имена файлов голосов на Windows – без учёта регистра
    if not names and clusters == 1 and len(people) == 1 and not split:
        if people[0].lower() not in {k.lower() for k in saved}:  # голоса нет – сверить не с чем; есть –
            names = people  # сверка ниже, как у всех: на записи может оказаться другой человек
    profiles = {} if names else saved
    if people:
        profiles = {k: v for k, v in profiles.items() if k.lower() in marked}
    if split:  # пользователь известен по микрофону: с голосами сверяются только остальные
        me = split[2]
        profiles = {k: v for k, v in profiles.items() if k.lower() != me.lower()}
        if me_id is not None:
            spans = [(s["start"], s["end"]) for s in segs if s["spk"] == me_id]
            if sum(b - a for a, b in spans) >= ME_SPEECH:
                me_emb = span_embedding(extractor(threads, models_dir), mic, sr, spans)
        names = list(names or [])
    if profiles:
        others = [s for s in segs if s["spk"] != me_id]
        refs = speaker_embeddings(extractor(threads, models_dir), voice, sr, others)
        named = match_profiles(refs, profiles, voice_sim)
        names = [named.get(k, f"Спикер {k + 1}") for k in range(n)]
    learn = {}
    if split and hints:
        hints = [h for h in hints if h[2].lower() != split[2].lower()]
    if hints:
        names = [names[k] if k < len(names) and names[k] else f"Спикер {k + 1}" for k in range(n)]
        by = hint_names(segs, hints, skip=me_id)
        for k, (name, _) in by.items():
            for k2 in range(n):  # то же имя по сохранённому голосу у другого – уступает подсказке
                if k2 != k and k2 not in by and names[k2] == name:
                    names[k2] = f"Спикер {k2 + 1}"
                    named.pop(k2, None)
            names[k], named[k] = name, name
        users = {k: name for k, (name, by_user) in by.items() if by_user}
        if users:
            refs = speaker_embeddings(extractor(threads, models_dir), voice, sr, [s for s in segs if s["spk"] in users])
            learn = {users[k]: e for k, e in refs.items()}
    if me_id is not None:  # пользователь – по имени, собеседники без имени – «Спикер 1, 2…» подряд, без него
        given = list(names)
        names, other = [], 0
        for k in range(n):
            if k == me_id:
                names.append(split[2])
                continue
            other += 1
            known = k in named or (k < len(given) and given[k] and given[k] != f"Спикер {k + 1}")
            names.append(given[k] if known else f"Спикер {other}")
        named.pop(me_id, None)
    turns = to_turns(labeled if split else assign_words(words, segs))
    t1 = time.time()
    if with_prosody:
        if progress:
            progress.stage(STAGE_PROSODY)
        base = prosody(samples, sr, turns, threads)
    else:
        base = {}
        for tr in turns:
            _plain(tr)
    p = {**(params or {}), "threshold": threshold, "clusters": clusters, "voice_sim": voice_sim, "threads": threads,
         "prosody": with_prosody, "people": people, "split": bool(split), "hints": len(hints or []),
         "names_given": bool(params and params.get("names_given")), "audio_sec": round(len(samples) / sr, 1),
         "diar_sec": round(t_diar, 1), "prosody_sec": round(time.time() - t1, 1)}
    txt, md = render(turns, base, names, title)
    data = export(turns, base, names, title, media, p, stem)
    return {"txt": txt, "md": md, "html": review_html(data), "data": data, "n": n, "named": named, "me_emb": me_emb,
            "learn": learn}
