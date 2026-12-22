"""Скачать модели заранее, например перед работой без интернета. Сами по себе они скачиваются при
первой нужде; здесь – то же самое разом: модели ролей (47 МБ) и детектор речи (0,6 МБ), а с
ключом --asr ещё и модель распознавания, с --device intel – и OpenVINO (87 МБ), с --device cuda – cuBLAS (568 МБ), если их нет.
Папка – models\\ программы (places.py).

    get_models.bat
    get_models.bat --asr gigaam-v4-rnnt
    get_models.bat --asr gigaam-v4-rnnt --device intel
"""
import argparse
import sys

import asr
import errors
import places
import speakers
from asr import chunks


def main() -> int:
    ap = argparse.ArgumentParser(description="Скачать модели заранее")
    ap.add_argument("--asr", choices=asr.names(), help="ещё и модель распознавания (Whisper – размер medium)")
    ap.add_argument("--device", default="cpu", help="для какого устройства модель распознавания: cpu, intel, cuda, vulkan "
                                                   "(для видеокарты другая сборка модели)")
    args = ap.parse_args()
    d = places.models()
    print(f"Папка моделей: {d}")
    speakers.seg_model(d)
    speakers.emb_model(d)
    chunks.vad_model(d)
    if args.device == "intel":
        from asr import ovruntime
        if not ovruntime.installed(d):
            ovruntime.fetch(d)
    if args.device == "cuda":
        from asr import cudalibs
        if not cudalibs.installed(d):
            cudalibs.fetch(d)
    if args.asr:
        asr.create(args.asr, device=args.device, models_dir=d)  # загрузка модели скачивает её файлы
    print("Готово: модели на месте")
    return 0


if __name__ == "__main__":
    sys.exit(errors.cli(main))
