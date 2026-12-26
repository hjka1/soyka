"""latest.json – по нему программа узнаёт о новой версии. Пишет рядом с подписанным установщиком.

    python rust/feed.py <версия> <установщик>

Подпись (<установщик>.sig) должна быть сделана тем ключом, чья открытая половина стоит в src/update.rs: с другим
установленные программы не примут обновление, поэтому такой релиз не собирается.
"""
import base64
import datetime
import json
import re
import sys
from pathlib import Path

RELEASES = "https://github.com/hjka1/soyka/releases/download"
KEY = re.search(r'Some\(k\) => k, None => "([^"]+)"', (Path(__file__).parent / "src" / "update.rs").read_text("utf-8")).group(1)


def signer(blob: str) -> bytes:
    """Номер ключа: 8 байт после двух букв алгоритма – и в ключе, и в подписи minisign."""
    return base64.b64decode(blob)[2:10]


def feed(version: str, setup: Path, key: str = KEY, base: str = "") -> dict:
    text = Path(f"{setup}.sig").read_text("utf-8").strip()
    lines = base64.b64decode(text).decode("utf-8").splitlines()
    if signer(lines[1]) != signer(key):
        sys.exit("Установщик подписан не тем ключом, что в src/update.rs")
    if f"version:{version}" not in lines[2].split("\t"):
        sys.exit(f"В подписи нет версии {version}: tauri signer sign --app-version {version}")
    one = {"signature": text, "url": f"{base or f'{RELEASES}/v{version}'}/{setup.name}", "size": setup.stat().st_size}
    return {"version": version, "pub_date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "platforms": {"windows-x86_64": one}}


if __name__ == "__main__":
    version, setup = sys.argv[1], Path(sys.argv[2])
    (setup.parent / "latest.json").write_text(json.dumps(feed(version, setup), indent=2) + "\n", "utf-8")
