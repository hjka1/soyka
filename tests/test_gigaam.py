"""GigaAM layer: chunking, phrase building, CTC and SentencePiece word timing. No audio, no network.
The RNN-T check against the model graph runs only when the model is already in models/."""
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from errors import SaysoError  # noqa: E402

from asr import chunks, gigaam  # noqa: E402
from asr.base import Word  # noqa: E402


def test_group_merges_up_to_limit_and_pads_into_pauses():
    spans = [(1.0, 5.0), (6.0, 20.0), (20.2, 30.0), (50.0, 51.0)]
    out = chunks.group(spans, total=60.0, max_len=25.0, pad=0.3)
    assert len(out) == 3
    assert out[0] == (0.7, 20.1)                        # 1..20 together, border in the middle of the short pause
    assert out[1][0] == pytest.approx(20.1) and out[1][1] == pytest.approx(30.3)
    assert out[2] == (49.7, 51.3)
    assert all(e - s <= 25.0 + 2 * 0.3 for s, e in out)


def test_group_cuts_at_the_longest_pause_not_the_last_one():
    # a greedy fill would end at 24 s and cut at the 0.1 s pause before 24.1
    spans = [(0.0, 10.0), (10.2, 20.0), (21.5, 24.0), (24.1, 30.0)]
    out = chunks.group(spans, total=30.0, max_len=25.0, pad=0.0)
    assert out == [(0.0, 20.0), (21.5, 30.0)]
    # the 3 s pause 2 s from the start is skipped (chunk shorter than min_len); of the rest the 0.5 s pause wins
    out2 = chunks.group([(0.0, 2.0), (5.0, 12.0), (12.5, 24.0), (24.3, 30.0)], total=30.0, max_len=25.0, pad=0.0)
    assert out2[0] == (0.0, 12.0)


def test_group_splits_overlong_speech_evenly():
    out = chunks.group([(0.0, 60.0)], total=60.0, max_len=25.0, pad=0.0)
    assert [round(e - s) for s, e in out] == [20, 20, 20]


def test_to_segments_breaks_on_sentence_end_gap_and_length():
    ws = [Word(0.0, 0.5, " Привет."), Word(0.6, 1.0, " Как"), Word(1.1, 1.5, " дела"),
          Word(3.0, 3.5, " Хорошо"), Word(3.6, 4.0, " всё")]
    segs = chunks.to_segments(ws, max_gap=1.0)
    assert [s.text for s in segs] == ["Привет.", "Как дела", "Хорошо всё"]
    assert (segs[1].start, segs[1].end) == (0.6, 1.5) and len(segs[2].words) == 2
    long = [Word(float(i), i + 0.5, " а") for i in range(30)]
    assert all(s.end - s.start <= 20.0 for s in chunks.to_segments(long, max_len=20.0))


def test_ctc_words_times_and_punctuation():
    tokens = {0: " ", 1: "д", 2: "а", 3: ",", 4: "н", 5: "е", 6: "т"}
    B = 9
    labels = np.array([B, 1, 1, 2, B, B, 3, 0, B, 4, 5, 5, 6, B])
    ws = gigaam.ctc_words(labels, B, tokens, shift=0.04)
    assert [w.text for w in ws] == [" да,", " нет"]
    assert ws[0].start == pytest.approx(0.04) and ws[0].end == pytest.approx(4 * 0.04)  # comma at frame 6 ignored
    assert ws[1].start == pytest.approx(9 * 0.04) and ws[1].end == pytest.approx(13 * 0.04)
    # the same letter twice in a row needs a blank between: "нн"
    ws2 = gigaam.ctc_words(np.array([4, B, 4]), B, tokens, 0.04)
    assert ws2[0].text == " нн"


class FakeSP:
    pieces = {1: "▁При", 2: "вет", 3: ",", 4: "▁мир", 5: "."}

    def id_to_piece(self, k):
        return self.pieces[k]

    def decode(self, ids):
        return "".join(self.pieces[k] for k in ids).replace("▁", " ")


def test_sp_words_group_by_word_start_and_ignore_trailing_punct():
    ws = gigaam.sp_words(FakeSP(), [(1, 2), (2, 4), (3, 15), (4, 20), (5, 21)], shift=0.04)
    assert [w.text for w in ws] == [" Привет,", " мир."]
    assert ws[0].start == pytest.approx(0.08) and ws[0].end == pytest.approx(5 * 0.04)
    assert ws[1].end == pytest.approx(21 * 0.04)


ADV = ROOT / "models" / "gigaam-v4" / "rnnt" / "v4_rnnt_advance.onnx"


@pytest.mark.skipif(not ADV.exists(), reason="GigaAM v4 RNN-T is not downloaded")
def test_numpy_rnnt_search_matches_model_graph():
    import onnxruntime as ort

    heads = ["e2e", "raw"]
    weights, blanks = gigaam.advance_weights(ADV, heads)
    graph = ort.InferenceSession(str(ADV), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(1)
    proj = (rng.standard_normal((2, 1, 120, 320)) * 3).astype(np.float32)
    (tokens,) = graph.run(None, {"projected": proj, "lengths": np.array([120], dtype=np.int64)})
    for i, hd in enumerate(heads):
        ref = tokens[:, i, 0]
        found = gigaam.RNNTHead(weights[hd], blanks[i]).decode(proj[i, 0])
        assert [k for k, _ in found] == ref[ref >= 0].tolist()
        assert all(0 <= t < 120 for _, t in found) and [t for _, t in found] == sorted(t for _, t in found)


def test_language_is_checked_before_any_work():
    ctc = gigaam.CTCBackend.__new__(gigaam.CTCBackend)  # no model load
    assert ctc.check_lang("ru") == "ru" and ctc.check_lang("en") == "en"
    with pytest.raises(SaysoError, match="не знает язык"):
        ctc.check_lang("de")
    assert gigaam.MultilingualBackend.check_lang("kz") == "kk"
    assert gigaam.MultilingualBackend.check_lang("de") == "de"
    with pytest.raises(SaysoError, match="не знает язык"):
        gigaam.RNNTBackend.check_lang("de")
    assert __import__("asr").backend_class("whisper").check_lang("ja") == "ja"  # Whisper: any language


def test_expected_hashes_from_manifest_and_sha256sums(tmp_path):
    (tmp_path / "rnnt").mkdir()
    (tmp_path / "rnnt" / "manifest.json").write_text('{"files": {"enc.onnx": {"bytes": 1, "sha256": "aa"}}}',
                                                     encoding="utf-8")
    (tmp_path / "ctc").mkdir()
    (tmp_path / "ctc" / "SHA256SUMS").write_text("bb  model.onnx\ncc *tokens.txt\n", encoding="utf-8")
    (tmp_path / "manifest.json").write_text('{"files": {"top.onnx": {"sha256": "dd"}}}', encoding="utf-8")
    got = gigaam.expected_hashes(tmp_path, ["rnnt/enc.onnx", "ctc/model.onnx", "top.onnx"])
    assert got[str(Path("rnnt/enc.onnx"))] == "aa" and got[str(Path("ctc/model.onnx"))] == "bb"
    assert got[str(Path("ctc/tokens.txt"))] == "cc" and got["top.onnx"] == "dd"
