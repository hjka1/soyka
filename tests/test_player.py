"""Сервер звука плеера (player.py): Range, токен, переименование посреди прослушивания, перекодировка."""
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import player  # noqa: E402


@pytest.fixture
def pl(tmp_path):
    rec = tmp_path / "встреча.m4a"
    rec.write_bytes(bytes(range(256)) * 4096)  # 1 МиБ: больше одного куска
    paths = {"id1": rec}
    p = player.Player(paths.get, cache=tmp_path / "cache")
    yield p, paths, rec
    p.close()


def get(url, rng=None):
    req = urllib.request.Request(url, headers={"Range": rng} if rng else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, dict(r.headers), r.read()


def test_whole_file_and_ranges(pl):
    p, _, rec = pl
    url = p.source("id1")["url"]
    data = rec.read_bytes()
    status, h, body = get(url)
    assert status == 200 and body == data and h["Accept-Ranges"] == "bytes" and h["Content-Type"] == "audio/mp4"
    status, h, body = get(url, "bytes=1000-1999")
    assert status == 206 and body == data[1000:2000] and h["Content-Range"] == f"bytes 1000-1999/{len(data)}"
    assert get(url, "bytes=1048000-")[2] == data[1048000:]
    assert get(url, "bytes=-10")[2] == data[-10:]
    with pytest.raises(urllib.error.HTTPError) as e:
        get(url, f"bytes={len(data)}-")
    assert e.value.code == 416


def test_wrong_token_unknown_id_and_missing_file(pl, tmp_path):
    p, paths, rec = pl
    url = p.source("id1")["url"]
    for bad in (url.replace(p._token, "x" * 22), url[:-3] + "zzz", url.rsplit("/a/", 1)[0] + "/t/../../etc"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(bad)
        assert e.value.code == 404
    assert p.source("nope") == {"error": "Записи нет в очереди"}
    paths["id2"] = tmp_path / "gone.m4a"
    assert p.source("id2") == {"error": "Файла записи нет"}


def test_rename_keeps_the_same_url_and_does_not_hold_the_file(pl):
    p, paths, rec = pl
    url = p.source("id1")["url"]
    get(url, "bytes=0-99")
    new = rec.with_name("Планёрка.m4a")
    rec.rename(new)  # плеер файл не держит
    paths["id1"] = new
    assert get(url, "bytes=0-99")[2] == new.read_bytes()[:100]


def test_unsupported_formats_are_converted_once(pl, tmp_path, monkeypatch):
    p, paths, _ = pl
    mkv = tmp_path / "видео.mkv"
    mkv.write_bytes(b"video")
    paths["v"] = mkv
    calls = []
    monkeypatch.setattr(player.audio, "to_m4a", lambda src, dst: (calls.append(src), shutil.copy(src, dst)))
    url = p.source("v")["url"]
    assert "/t/" in url and get(url)[2] == b"video"
    assert p.source("v")["url"] == url and len(calls) == 1
    assert "/t/" in p.source("id1", convert=True)["url"]  # не заиграл – перекодировать и родной формат
    p.close()
    assert not (tmp_path / "cache").exists()
