"""Звук записей для плеера окна: локальный http-сервер с Range (перемотка), только на 127.0.0.1.

Страница окна открыта по http, file:// ей закрыт, поэтому звук отдаётся отсюда:
- /<токен>/a/<id записи> – сам файл записи; путь берётся из очереди при каждом запросе, так что после
  переименования тот же адрес ведёт к новому имени;
- /<токен>/t/<имя> – перекодированный звук из временной папки, для форматов, которые окно не играет
  (mkv, mov, avi): ffmpeg -> .m4a один раз на файл, кэш удаляется при закрытии.
Случайный токен в адресе: другие страницы и программы на этой машине чужие записи не прочитают.
Файл записи открывается только на время чтения одного куска – плеер не держит его и не мешает
переименованию.
"""
from __future__ import annotations

import hashlib
import mimetypes
import re
import secrets
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote

import audio

# что играет окно (WebView2 = Chromium) само; остальное перекодируется
NATIVE = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".mp4", ".webm"}
TYPES = {".m4a": "audio/mp4", ".mp4": "video/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
         ".flac": "audio/flac", ".aac": "audio/aac", ".webm": "video/webm"}
CHUNK = 256 * 1024
RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


class Player:
    def __init__(self, resolve: Callable[[str], Path | None], cache: Path | None = None):
        """resolve: id записи -> путь её файла (None – нет такой записи)."""
        self._resolve = resolve
        self._cache = cache  # временная папка создаётся при первой перекодировке
        self._token = secrets.token_urlsafe(16)
        self._lock = threading.Lock()  # одна перекодировка за раз: второй запрос того же файла ждёт готовый
        self._server: ThreadingHTTPServer | None = None

    # ---------------------------------------------------------------- сервер
    def start(self) -> None:
        if self._server:
            return
        player = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                player._serve(self)

            def log_message(self, *args):  # без вывода в консоль на каждый кусок
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._cache:
            shutil.rmtree(self._cache, ignore_errors=True)

    def _base(self) -> str:
        self.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/{self._token}"

    # ---------------------------------------------------------------- адрес звука записи
    def source(self, id: str, convert: bool = False) -> dict:
        """{"url"} – что дать плееру; {"error"} – чего нет. convert – перекодировать, даже если формат
        окно вроде бы играет (не заиграло: необычный кодек внутри mp4)."""
        path = self._resolve(id)
        if path is None:
            return {"error": "Записи нет в очереди"}
        if not path.is_file():
            return {"error": "Файла записи нет"}
        if path.suffix.lower() in NATIVE and not convert:
            return {"url": f"{self._base()}/a/{quote(id)}"}
        try:
            name = self._converted(path)
        except (audio.AudioError, OSError) as e:
            return {"error": str(e)}
        return {"url": f"{self._base()}/t/{name}"}

    def _converted(self, path: Path) -> str:
        st = path.stat()
        name = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:20] + ".m4a"
        with self._lock:
            if self._cache is None:
                self._cache = Path(tempfile.mkdtemp(prefix="sayso-player-"))
            out = self._cache / name
            if not out.exists():
                self._cache.mkdir(parents=True, exist_ok=True)
                tmp = out.with_suffix(".part")
                audio.to_m4a(path, tmp)
                tmp.replace(out)  # недоделанный файл плееру не отдаётся
        return name

    # ---------------------------------------------------------------- отдача
    def _file(self, url_path: str) -> Path | None:
        parts = url_path.split("?", 1)[0].split("/")
        if len(parts) != 4 or parts[0] or parts[1] != self._token:
            return None
        kind, key = parts[2], unquote(parts[3])
        if kind == "a":
            return self._resolve(key)
        if kind == "t" and self._cache and re.fullmatch(r"[0-9a-f]{20}\.m4a", key):
            return self._cache / key
        return None

    def _serve(self, h: BaseHTTPRequestHandler) -> None:
        path = self._file(h.path)
        try:
            size = path.stat().st_size if path else -1
        except OSError:
            size = -1
        if size < 0:
            h.send_error(404)
            return
        start, end, status = 0, size - 1, 200
        m = RANGE.match(h.headers.get("Range", "").strip())
        if m and (m[1] or m[2]):
            if m[1]:
                start, end = int(m[1]), min(int(m[2]), size - 1) if m[2] else size - 1
            else:  # bytes=-N: последние N байт
                start = max(0, size - int(m[2]))
            if start > end or start >= size:
                h.send_response(416)
                h.send_header("Content-Range", f"bytes */{size}")
                h.end_headers()
                return
            status = 206
        h.send_response(status)
        h.send_header("Content-Type", TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
                      or "application/octet-stream")
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Content-Length", str(end - start + 1))
        h.send_header("Cache-Control", "no-store")
        if status == 206:
            h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        h.end_headers()
        pos = start
        try:
            while pos <= end:
                path = self._file(h.path) or path  # запись переименовали посреди прослушивания – новое имя
                with open(path, "rb") as f:  # открыт только на время куска: переименованию не мешает
                    f.seek(pos)
                    data = f.read(min(CHUNK, end - pos + 1))
                if not data:
                    break
                h.wfile.write(data)
                pos += len(data)
        except (OSError, ConnectionError):
            pass  # плеер перемотал или закрылся; файл переименовали – плеер спросит заново
