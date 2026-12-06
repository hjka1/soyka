"""Локальная расшифровка лекций: видео/аудио -> .txt (с метками времени) + .srt.

Работает офлайн, ничего никуда не отправляет. Модель распознавания выбирается ключом --asr
(список в asr/__init__.py, по умолчанию GigaAM v4 RNN-T; --model без --asr выбирает Whisper
этого размера), устройство ключом --device.
Запись лежит в своей папке: lecture\\lecture.mp4 (файл из другого места копируется туда, сам он
остаётся), результат – в папке модели: lecture\\gigaam-v4-rnnt\\lecture – текст.txt, у Whisper
lecture\\whisper-medium\\..., так что прогоны разных моделей не затирают друг друга (results.py).
Уже расшифрованные файлы пропускаются. Сам прогон записи – pipeline.py, здесь только командная
строка: разобрать ключи, собрать файлы и пройти их по очереди. Ctrl+C сохраняет распознанный
до этого места текст с пометкой, где остановлено; тот же запуск ещё раз продолжит с этого места.

Примеры:
    transcribe.bat "C:\\path\\lecture.mp4"
    transcribe.bat "C:\\path\\папка_с_лекциями"
    transcribe.bat lecture.mp4 --model small --force
    transcribe.bat meeting.mp4 --speakers --names "Анна,Борис,Вера"
    transcribe.bat meeting.mp4 --asr whisper --device cuda

С --speakers в папке модели появляются ещё три файла: «– спикеры.txt» (кто что сказал),
«– интонация.md» (интонация по репликам) и «– правки.html» (страница правок для оператора: открыть
в браузере, исправить имена, говорящих, слова и контуры, сохранить .review.json и перетащить его на
apply_review.bat). Число людей определяется само, --clusters N задаёт его жёстко. Имена берутся
из voices/ по голосу (после первой правки оператором) или из --names по порядку появления.

Прогресс виден в терминале и в файле служебные\\<запись>.progress.txt в папке записи (этап, доля,
сколько осталось); его можно держать открытым в редакторе, он обновляется сам.
"""
import argparse
import sys
from pathlib import Path

import asr
import errors
import places
import results
from errors import SaysoError
from pipeline import MEDIA_EXT, Job, Options, Runner


def collect(paths: list[str]) -> list[Path]:
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(f for f in p.rglob("*") if f.suffix.lower() in MEDIA_EXT
                            and not f.name.lower().endswith(".part.wav"))  # дорожки диктофона, не сведённые в запись
        elif p.is_file():
            files.append(p)
        else:
            print(f"Не найдено: {p}")
    seen, out = set(), []  # в папке могут быть и запись, и её копия в своей папке: одна запись
    for f in files:
        key = str(results.home_of(f)).casefold()
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def to_home(f: Path) -> Path:
    """Запись – в своей папке (results.place): файл из другого места копируется, он сам остаётся."""
    home = results.place(f)
    if home != f:
        print(f"Копия записи в её папке: {home}")
    return home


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
    ap.add_argument("--no-prosody", action="store_true", help="роли без интонации: без .prosody.md, чуть быстрее")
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
    default = (asr.DEFAULT, None)
    if args.asr is None and args.model is None:  # модель по умолчанию из настроек окна
        try:
            default = results.from_tag(places.default_model()) or default
        except SaysoError:
            pass  # испорченный settings.json: здесь хватит встроенной модели, папку моделей он остановит и так
    picked = pick_asr(args.asr, args.model, args.lang, args.device, default=default[0])
    if args.asr is None and picked == "whisper" and default[0] == "whisper" and args.model is None:
        args.model = default[1]
    args.asr = picked
    opts = Options(asr=args.asr, device=args.device, model=args.model, lang=args.lang, speakers=args.speakers,
                   prosody=not args.no_prosody, threads=args.threads or 0, threshold=args.threshold,
                   voice_sim=args.voice_sim, force=args.force)
    names = [n.strip() for n in args.names.split(",") if n.strip()]
    jobs = [Job(to_home(f), args.clusters, names) for f in collect(args.paths)]
    runner = Runner(opts)
    todo = [j for j in jobs if args.force or not runner.done(j)]
    for j in jobs:
        if j not in todo:
            print(f"Пропуск (уже готово): {j.recording.name}")
    for n, job in enumerate(todo, 1):
        print(f"\n=== {job.recording.name}" + (f"  (файл {n} из {len(todo)})" if len(todo) > 1 else ""))
        try:
            runner.run(job)
        except KeyboardInterrupt:
            left, prog = len(todo) - n, results.recording_file(job.recording, results.PROGRESS)
            print("\nОстановлено (Ctrl+C)" + (f", не начаты ещё {left}" if left else "")
                  + (f". Подробности – {prog.name}" if prog.exists() else ""))
            return 130
    return 0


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


def pick_asr(name: str | None, whisper_size: str | None, lang: str | None = "ru", device: str = "cpu",
             default: str = asr.DEFAULT) -> str:
    """Модель, если --asr не задан. «--model small» по-прежнему значит Whisper small. Если модель
    по умолчанию не знает язык или не работает на устройстве, берётся первая из FALLBACK, которая
    умеет и то и другое (--lang de --device intel -> Multilingual-v2, --device cuda -> Whisper)."""
    if name is None:
        if whisper_size:
            print("Модель распознавания: Whisper (задан --model; выбрать явно – ключ --asr)")
            return "whisper"
        fits = lambda c: (c.languages is None or lang in c.languages) and device in c.devices  # noqa: E731
        cls = asr.backend_class(default)
        if fits(cls):
            return default
        why = (f"{cls.title} не знает язык «{lang}»" if cls.languages is not None and lang not in cls.languages
               else f"{cls.title} не работает на «{device}»")
        for alt in FALLBACK:
            if fits(asr.backend_class(alt)):
                print(f"Модель распознавания: {asr.backend_class(alt).title} ({why}; выбрать явно – ключ --asr)")
                return alt
        return default  # не подходит ничего: asr.create объяснит, что именно
    if whisper_size and name != "whisper":
        raise SaysoError(f"--model {whisper_size} – это размер Whisper, а выбрана модель {name}. "
                         f"Уберите --model или укажите --asr whisper")
    return name


if __name__ == "__main__":
    sys.exit(errors.cli(main))
