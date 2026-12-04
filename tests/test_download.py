"""Model downloader: resume after a dropped connection, checksum check. Local HTTP server, no internet."""
import hashlib
import http.server
import io
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from asr import download as dl  # noqa: E402

DATA = bytes(range(256)) * 20000  # 5 MB


class Handler(http.server.BaseHTTPRequestHandler):
    requests: list = []

    def do_GET(self):
        rng = self.headers.get("Range")
        Handler.requests.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        body = DATA[start:]
        self.send_response(206 if rng else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if len(Handler.requests) == 1:  # first time: drop the connection halfway
            self.wfile.write(body[: len(body) // 2])
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    Handler.requests = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/model.onnx"
    srv.shutdown()


def test_resumes_after_dropped_connection_and_checks_sha(server, tmp_path, monkeypatch):
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    dst = tmp_path / "m" / "model.onnx"
    dl.download(server, dst, hashlib.sha256(DATA).hexdigest(), timeout=5, out=io.StringIO())
    assert dst.read_bytes() == DATA and not dst.with_name("model.onnx.part").exists()
    assert Handler.requests[0] is None and Handler.requests[1].startswith("bytes=") and Handler.requests[1] != "bytes=0-"


def test_wrong_checksum_is_rejected(server, tmp_path, monkeypatch):
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    dst = tmp_path / "model.onnx"
    with pytest.raises(SystemExit, match="sha256"):
        dl.download(server, dst, "0" * 64, timeout=5, out=io.StringIO())
    assert not dst.exists() and not dst.with_name("model.onnx.part").exists()
