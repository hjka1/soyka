"""bench_asr: normalisation, WER alignment and speaker matching across models with different word timing."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bench_asr  # noqa: E402


def test_tokens_normalise_case_punct_yo_and_hyphens():
    assert bench_asr.tokens("Ну, Ёлки-палки! Это 2027 год.") == ["ну", "елкипалки", "это", "2027", "год"]
    assert bench_asr.tokens("Größer, қазақ_тілі!") == ["größer", "қазақ", "тілі"]


def test_align_counts_sub_del_ins():
    ops = bench_asr.align("я иду домой сейчас".split(), "я пойду домой сейчас же".split())
    kinds = [o[0] for o in ops]
    assert kinds.count("sub") == 1 and kinds.count("ins") == 1 and kinds.count("del") == 0
    assert ("sub", "иду", "пойду") in ops


def turns(*spec):
    """spec: (spk, [(word, start, end), ...]) -> review/auto data"""
    return {"turns": [{"spk": spk, "words": [{"w": " " + w, "s": s, "e": e} for w, s, e in ws]} for spk, ws in spec]}


def test_compare_maps_speaker_numbers_and_tolerates_shifted_times():
    truth = turns((0, [("привет", 0.0, 0.5), ("как дела", 0.6, 1.2)]), (1, [("хорошо", 2.0, 2.5)]))
    # model: other speaker numbers, slightly other times, one wrong word, "как дела" as two words
    hyp = turns((5, [("привет", 0.05, 0.5), ("как", 0.6, 0.9), ("тела", 0.9, 1.2)]), (2, [("хорошо", 2.1, 2.6)]))
    r = bench_asr.compare(truth, hyp, 0.0, 10.0)
    assert r["n"] == 4 and r["sub"] == 1 and r["wer"] == pytest.approx(0.25)
    assert r["spk"] == pytest.approx(1.0) and r["lost"] == 0


def test_compare_window_and_lost_words():
    truth = turns((0, [("раз", 0.0, 0.5), ("два", 5.0, 5.5), ("три", 20.0, 20.5)]))
    hyp = turns((0, [("раз", 0.0, 0.5)]))
    r = bench_asr.compare(truth, hyp, 0.0, 10.0)  # "три" is outside the window
    assert r["n"] == 2 and r["del"] == 1 and r["lost"] == 1 and r["spk"] == pytest.approx(0.5)


def test_align_long_input_and_edge_cases():
    assert bench_asr.align([], ["а"]) == [("ins", None, "а")]
    assert bench_asr.align(["а"], []) == [("del", "а", None)]
    ref = ("раз два три " * 400).split()
    hyp = list(ref)
    hyp[5], hyp[600] = "пять", "шесть"
    del hyp[900]
    kinds = [o[0] for o in bench_asr.align(ref, hyp)]
    assert kinds.count("sub") == 2 and kinds.count("del") == 1 and kinds.count("ins") == 0


def test_find_autos_takes_only_this_recordings_models(tmp_path):
    import results

    for stem in ("встреча", "встреча.v2"):
        for tag in ("whisper-medium", "gigaam-v4-rnnt"):
            js = results.Result(tmp_path, stem, tag).path(results.AUTO)
            results.prepared(js).write_text("{}", encoding="utf-8")
    got = sorted(p.relative_to(tmp_path).as_posix() for p in bench_asr.find_autos(tmp_path, "встреча"))
    assert got == ["gigaam-v4-rnnt/служебные/встреча.auto.json", "whisper-medium/служебные/встреча.auto.json"]
