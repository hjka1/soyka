"""Скачивание моделей: докачка с места обрыва, переподключение при зависшей связи, проверка sha256.

Загрузчик huggingface_hub у нас дважды повис без ошибки посреди файла на 800 МБ, поэтому
файлы берутся напрямую по ссылке. Недокачанный файл лежит рядом как <имя>.part и
продолжается при следующем запуске.
"""
from __future__ import annotations

import hashlib
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from errors import SaysoError

TIMEOUT = 30  # секунд без единого байта = связь зависла, переподключиться
RETRIES = 8


def hf_url(repo: str, rev: str, path: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/{rev}/{path}"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22):
            h.update(block)
    return h.hexdigest()


def whole(e: urllib.error.HTTPError, have: int, part: Path, sha256: str | None) -> bool:
    """Ответ 416 на докачку: .part уже весь? Так бывает, если прошлый запуск оборвался между
    последним байтом и переименованием. Размер – из Content-Range «bytes */N», иначе по sha256."""
    size = (e.headers.get("Content-Range", "") if e.headers else "").rpartition("/")[2]
    if size.isdigit():
        return int(size) == have
    return bool(sha256) and sha256_of(part) == sha256


def download(url: str, dst: Path, sha256: str | None = None, timeout: float = TIMEOUT,
             retries: int = RETRIES, out=None, mismatch: str = "Запустите ещё раз") -> Path:
    """mismatch: что сказать, если sha256 не совпал (по умолчанию файл просто побился в пути)."""
    out = out or sys.stdout
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    shown = 0.0
    attempt = 0  # неудачные попытки; перезапуск с нуля после 416 попыткой не считается
    while True:
        have = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "sayso"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                if have and r.status != 206:  # сервер не умеет докачку: заново
                    have = 0
                total = have + int(r.headers.get("Content-Length") or 0)
                with open(part, "ab" if have else "wb") as f:
                    while block := r.read(1 << 20):
                        f.write(block)
                        have += len(block)
                        if total >= 1 << 20 and time.monotonic() - shown > 1:
                            shown = time.monotonic()
                            print(f"\r  {dst.name}: {have * 100 // total}% ({have >> 20} из {total >> 20} МБ)",
                                  end="", file=out, flush=True)
            if total and have < total:  # сервер закрыл связь молча, не дослав файл
                raise ConnectionError(f"получено {have >> 20} из {total >> 20} МБ")
            break
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:  # докачивать нечего: .part уже целый или не сходится с файлом на сервере
                if whole(e, have, part, sha256):
                    break
                part.unlink()
                continue
            attempt += 1
            if attempt >= retries or e.code in (401, 403, 404):
                raise SaysoError(f"Не удалось скачать {url}: HTTP {e.code}")
            err = f"HTTP {e.code}"
        except (urllib.error.URLError, OSError) as e:
            attempt += 1
            if attempt >= retries:
                raise SaysoError(f"Не удалось скачать {url}: {e}. Запустите ещё раз, скачанное не пропадёт")
            err = str(e)
        print(f"\n  связь прервалась ({err}), продолжаю с {have >> 20} МБ...", file=out, flush=True)
        time.sleep(min(2 * attempt, 10))
    if shown:
        print(file=out)
    if sha256:
        got = sha256_of(part)
        if got != sha256:
            part.unlink()
            raise SaysoError(f"{dst.name}: файл не совпал с проверенным (sha256 {got[:12]}…, ждали {sha256[:12]}…). "
                             f"{mismatch}")
    part.replace(dst)
    return dst
