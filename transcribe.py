"""Локальная расшифровка лекций: видео/аудио -> .txt (с метками времени) + .srt.

Работает офлайн, ничего никуда не отправляет. Модель распознавания выбирается ключом --asr
(список в asr/__init__.py, по умолчанию GigaAM v4 RNN-T; --model без --asr выбирает Whisper
этого размера), устройство ключом --device.
Результат кладётся рядом с исходным файлом. Уже расшифрованные файлы пропускаются.
У Whisper имена файлов прежние (lecture.txt), у других моделей с суффиксом модели
(lecture.<модель>.txt), так что прогоны разных моделей не затирают друг друга.

Примеры:
    transcribe.bat "C:\\path\\lecture.mp4"
    transcribe.bat "C:\\path\\папка_с_лекциями"
    transcribe.bat lecture.mp4 --model small --force
    transcribe.bat meeting.mp4 --speakers --names "Анна,Борис,Вера"
    transcribe.bat meeting.mp4 --asr whisper --device cuda

С --speakers рядом появляются ещё три файла: .speakers.txt (кто что сказал), .prosody.md
(интонация по репликам) и .review.html (страница правок для оператора: открыть в браузере,
исправить имена, говорящих, слова и контуры, сохранить .review.json и перетащить его на
apply_review.bat). Число людей определяется само, --clusters N задаёт его жёстко. Имена берутся
из voices/ по голосу (после первой правки оператором) или из --names по порядку появления.

Прогресс виден в терминале и в файле .progress.txt рядом с записью (этап, доля, сколько
осталось); его можно держать открытым в редакторе, он обновляется сам.
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import asr

MEDIA_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4a", ".mp3", ".wav", ".ogg", ".flac", ".aac"}
MODELS_DIR = Path(__file__).resolve().parent / "models"


def ts(seconds: float, srt: bool = False) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}" if srt else f"{h:02}:{m:02}:{s:02}"


def extract_audio(src: Path, dst: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)],
        check=True,
    )


def collect(paths: list[str]) -> list[Path]:
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(f for f in p.rglob("*") if f.suffix.lower() in MEDIA_EXT)
        elif p.is_file():
            files.append(p)
        else:
            print(f"Не найдено: {p}")
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description="Локальная расшифровка лекций")
    ap.add_argument("paths", nargs="*", help="файлы или папки")
    ap.add_argument("--asr", default=None, choices=asr.names(),
                    help=f"модель распознавания (по умолчанию {asr.DEFAULT}, а с --model – whisper)")
    ap.add_argument("--device", default="cpu",
                    help="на чём считать распознавание: cpu, intel (встроенная видеокарта Intel) или cuda (NVIDIA); "
                         "что есть на этой машине – --list-devices")
    ap.add_argument("--list-devices", action="store_true", help="показать, на чём может работать каждая модель, и выйти")
    ap.add_argument("--model", default=None,
                    help="размер Whisper: tiny/base/small/medium/large-v3 (по умолчанию medium); "
                         "без --asr сам выбирает Whisper")
    ap.add_argument("--lang", default="ru")
    ap.add_argument("--force", action="store_true", help="перерасшифровать, даже если .txt уже есть")
    ap.add_argument("--speakers", action="store_true", help="роли (кто говорил) и интонация, файлы .speakers.txt и .prosody.md")
    ap.add_argument("--names", default="", help="имена по порядку первого появления: Анна,Борис,Вера")
    ap.add_argument("--clusters", type=int, default=-1, help="число людей, если известно (иначе определяется само)")
    ap.add_argument("--threshold", type=float, default=0.9, help="порог кластеризации голосов, выше = меньше людей")
    ap.add_argument("--threads", type=int, default=None,
                    help="потоков процессора для распознавания и ролей (по умолчанию по устройству процессора: "
                         "у гибридных – потоки быстрых ядер, у остальных – по одному на ядро; все потоки – не быстрее)")
    ap.add_argument("--voice-sim", type=float, default=0.6, help="порог сходства с голосами из voices/ для подписи по имени")
    args = ap.parse_args()
    if args.list_devices:
        list_devices()
        return 0
    if not args.paths:
        ap.error("укажите файл или папку")
    args.asr = pick_asr(args.asr, args.model, args.lang, args.device)
    if args.threads is None:
        from asr.devices import cpu_threads

        args.threads = cpu_threads()

    def done(f: Path) -> bool:
        out = outputs(f, args.asr)
        if not out(".txt").exists():
            return False
        return not args.speakers or out(".speakers.txt").exists()

    files = collect(args.paths)
    todo = [f for f in files if args.force or not done(f)]
    for f in files:
        if f not in todo:
            print(f"Пропуск (уже готово): {f.name}")
    if not todo:
        return 0

    model = asr.create(args.asr, device=args.device, models_dir=MODELS_DIR, model=args.model, lang=args.lang,
                       threads=args.threads)

    from progress import Progress

    for n, src in enumerate(todo, 1):
        print(f"\n=== {src.name}" + (f"  (файл {n} из {len(todo)})" if len(todo) > 1 else ""))
        prog = Progress(src, stages(args.speakers, args.clusters))
        try:
            transcribe_one(model, src, args, prog)
        except BaseException as e:
            prog.fail(e)
            raise
        prog.finish()
    return 0


STAGE_AUDIO = "Подготовка аудио"
STAGE_TEXT = "Текст"


def list_devices() -> None:
    """Для каждой модели: доступные устройства и почему недоступны остальные."""
    from asr import devices

    seen = {}
    for name in asr.names():
        cls = asr.backend_class(name)
        key = (cls.devices, cls.cuda_runtime)
        if key not in seen:
            seen[key] = devices.detect(cls.devices, cls.cuda_runtime)
        print(f"{name}{' (по умолчанию)' if name == asr.DEFAULT else ''}:")
        for d in seen[key]:
            print(f"  {'да ' if d.ok else 'нет'}  --device {d.key:5}  {d.title}: {d.why}"
                  + (f" ({d.note})" if d.note else ""))


FALLBACK = ("gigaam-ml-v2", "whisper")  # если модель по умолчанию не умеет язык или устройство


def pick_asr(name: str | None, whisper_size: str | None, lang: str | None = "ru", device: str = "cpu") -> str:
    """Модель, если --asr не задан. «--model small» по-прежнему значит Whisper small. Если модель
    по умолчанию не знает язык или не работает на устройстве, берётся первая из FALLBACK, которая
    умеет и то и другое (--lang de --device intel -> Multilingual-v2, --device cuda -> Whisper)."""
    if name is None:
        if whisper_size:
            print("Модель распознавания: Whisper (задан --model; выбрать явно – ключ --asr)")
            return "whisper"
        fits = lambda c: (c.languages is None or lang in c.languages) and device in c.devices  # noqa: E731
        cls = asr.backend_class(asr.DEFAULT)
        if fits(cls):
            return asr.DEFAULT
        why = (f"{cls.title} не знает язык «{lang}»" if cls.languages is not None and lang not in cls.languages
               else f"{cls.title} не работает на «{device}»")
        for alt in FALLBACK:
            if fits(asr.backend_class(alt)):
                print(f"Модель распознавания: {asr.backend_class(alt).title} ({why}; выбрать явно – ключ --asr)")
                return alt
        return asr.DEFAULT  # не подходит ничего: asr.create объяснит, что именно
    if whisper_size and name != "whisper":
        raise SystemExit(f"--model {whisper_size} – это размер Whisper, а выбрана модель {name}. "
                         f"Уберите --model или укажите --asr whisper")
    return name


def stages(with_speakers: bool, clusters: int = -1) -> list[str]:
    if not with_speakers:
        return [STAGE_AUDIO, STAGE_TEXT]
    import speakers
    roles = [s for s in speakers.STAGES if clusters < 0 or s != speakers.STAGE_MERGE]
    return [STAGE_AUDIO, STAGE_TEXT, *roles]


def outputs(src: Path, asr_name: str):
    """out(".txt") -> путь результата для этой записи и модели (см. asr.out_stem)."""
    stem = asr.out_stem(src, asr_name)
    return lambda ext: stem.with_name(stem.name + ext)


def transcribe_one(model: asr.Backend, src: Path, args, prog) -> None:
    t0 = time.time()
    out = outputs(src, model.name)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        prog.stage(STAGE_AUDIO)
        extract_audio(src, wav)
        prog.stage(STAGE_TEXT)
        t_text = time.time()  # без извлечения звука: в журнал идёт время самого распознавания
        segments, duration = model.transcribe(wav, args.lang, words=args.speakers)
        txt_lines, srt_blocks, words = [], [], []
        for seg in segments:
            if not seg.text:
                continue
            txt_lines.append(f"[{ts(seg.start)}] {seg.text}")
            srt_blocks.append(f"{len(srt_blocks) + 1}\n{ts(seg.start, True)} --> {ts(seg.end, True)}\n{seg.text}\n")
            for w in seg.words:
                words.append({"start": w.start, "end": w.end, "word": w.text})
            prog.update(seg.end, duration, f"{ts(seg.end)} / {ts(duration)}")

        out(".txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8")
        out(".srt").write_text("\n".join(srt_blocks), encoding="utf-8")
        text_sec = time.time() - t_text
        prog.note(f"  Текст ({model.label}, {model.device}) за {time.time() - t0:.0f} с -> {out('.txt')}")
        roles_sec = None

        if args.speakers and words:
            import speakers
            t1 = time.time()
            names = [n.strip() for n in args.names.split(",") if n.strip()]
            stem = out("").name
            r = speakers.run(wav, words, names, stem, args.threads, args.clusters, args.threshold,
                             media=src.name, voice_sim=args.voice_sim,
                             params={"asr": model.name, "model": model.model, "device": model.device,
                                     "names_given": bool(names), "text_sec": round(time.time() - t0)},
                             progress=prog, stem=stem)
            out(".speakers.txt").write_text(r["txt"], encoding="utf-8")
            out(".prosody.md").write_text(r["md"], encoding="utf-8")
            out(".review.html").write_text(r["html"], encoding="utf-8")
            # нетронутый автоматический результат: с ним bench_quality.py сравнивает правки оператора
            out(".auto.json").write_text(json.dumps(r["data"], ensure_ascii=False), encoding="utf-8")
            by_voice = f", по голосу узнаны: {', '.join(r['named'].values())}" if r["named"] else ""
            roles_sec = time.time() - t1
            prog.note(f"  Роли за {roles_sec:.0f} с, людей {r['n']}{by_voice} -> {out('.speakers.txt')}")
            prog.note(f"  Правки оператора: открой {out('.review.html').name}, сохрани .review.json, "
                      f"перетащи его на apply_review.bat")
    log_run(model, args.threads, duration, text_sec, roles_sec)


RUNS = Path(__file__).resolve().parent / "calibration" / "runs.jsonl"


def log_run(model: asr.Backend, threads: int, audio_sec: float, text_sec: float, roles_sec: float | None,
            path: Path = RUNS) -> None:
    """Строка в журнал прогонов этой машины: по нему окно оценивает время следующего прогона,
    и видно, помогает ли другое число потоков. Только числа, без имён записей."""
    from datetime import datetime

    rec = {"date": datetime.now().isoformat(timespec="seconds"), "asr": model.name, "model": model.model,
           "device": model.device, "threads": threads, "audio_sec": round(audio_sec, 1),
           "text_sec": round(text_sec, 1), "roles_sec": None if roles_sec is None else round(roles_sec, 1)}
    try:
        path.parent.mkdir(exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass  # журнал – подсказка для оценки времени, без него расшифровка не должна падать


if __name__ == "__main__":
    sys.exit(main())
