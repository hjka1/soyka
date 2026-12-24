"""Сравнение моделей распознавания на одной записи: текст и роли против выправленного эталона.

    bench_asr.bat "C:\\path\\meeting.review.json" --to 300
    bench_asr.bat "C:\\path\\meeting.review.json" --from 60 --to 360 --times times.txt

Эталон = .review.json, выправленный на странице правок (любой модели). Сравниваются все
.auto.json этой записи: <папка записи>/<модель>/служебные/<запись>.auto.json (results.py).
Слова разных моделей не совпадают по времени, поэтому:
- текст: WER по нормализованным словам (без регистра, знаков, ё = е) в окне --from..--to;
- роли: каждое слово эталона получает говорящего по ближайшему слову модели во времени,
  номера говорящих модели сопоставляются с эталоном так, чтобы совпало больше всего слов.
Время распознавания текста берётся из .auto.json; --times: файл «модель<TAB>секунды» с полным
временем прогонов (модель – как в --asr или как в таблице), тогда будет и оно.
"""
import argparse
import bisect
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import errors
import places
import results
from bench_quality import best_mapping
from errors import SoykaError

WORD = re.compile(r"[^\W_]+")  # буквы и цифры любого алфавита: größer, қазақ – одно слово
NEAR = 1.0  # слово модели дальше этого от слова эталона = говорящий не найден


def tokens(text: str) -> list[str]:
    return WORD.findall(text.lower().replace("ё", "е").replace("-", ""))


def timed_tokens(data: dict, lo: float, hi: float) -> list[tuple[str, float, int]]:
    """[(слово, середина по времени, говорящий)] в окне lo..hi. Правленое «слово» эталона
    может содержать несколько слов: у них общее время."""
    out = []
    for tr in data["turns"]:
        for w in tr["words"]:
            mid = (w["s"] + w["e"]) / 2
            if lo <= mid < hi:
                out += [(t, mid, tr["spk"]) for t in tokens(w["w"])]
    return out


DIAG, UP, LEFT = 0, 1, 2


def align(ref: list[str], hyp: list[str]) -> list[tuple[str, str | None, str | None]]:
    """Выравнивание Левенштейна: [(операция, слово эталона, слово модели)], операции ok/sub/del/ins.
    Хранятся две строки расстояний и по байту направления на клетку: час встречи (~9000 слов
    с каждой стороны) – около 80 МБ, а не гигабайты списков из int."""
    n, m = len(ref), len(hyp)
    prev = list(range(m + 1))
    back = [bytearray([LEFT]) * (m + 1)]
    for i in range(1, n + 1):
        ri, row, bk = ref[i - 1], [i] + [0] * m, bytearray(m + 1)
        bk[0] = UP
        for j in range(1, m + 1):
            diag, up, left = prev[j - 1] + (ri != hyp[j - 1]), prev[j] + 1, row[j - 1] + 1
            if diag <= up and diag <= left:
                row[j] = diag
            elif up <= left:
                row[j], bk[j] = up, UP
            else:
                row[j], bk[j] = left, LEFT
        back.append(bk)
        prev = row
    ops, i, j = [], n, m
    while i or j:
        step = back[i][j] if i and j else (UP if i else LEFT)
        if step == DIAG:
            ops.append(("ok" if ref[i - 1] == hyp[j - 1] else "sub", ref[i - 1], hyp[j - 1]))
            i, j = i - 1, j - 1
        elif step == UP:
            ops.append(("del", ref[i - 1], None))
            i -= 1
        else:
            ops.append(("ins", None, hyp[j - 1]))
            j -= 1
    return ops[::-1]


def speaker_accuracy(truth: list, hyp: list) -> tuple[float, int]:
    """Доля слов эталона, у которых говорящий совпал (после сопоставления номеров), и сколько
    слов эталона не нашли соседа у модели ближе NEAR секунд."""
    if not truth:
        return 0.0, 0
    mids = [t for _, t, _ in hyp]
    pairs, lost = [], 0
    for _, t, spk in truth:
        k = bisect.bisect_left(mids, t)
        near = [c for c in (k - 1, k) if 0 <= c < len(mids)]
        c = min(near, key=lambda c: abs(mids[c] - t), default=None)
        if c is None or abs(mids[c] - t) > NEAR:
            lost += 1
            continue
        pairs.append((hyp[c][2], spk))
    overlap = {}
    for a, s in pairs:
        overlap[(a, s)] = overlap.get((a, s), 0.0) + 1.0
    mapping = best_mapping(overlap, sorted({a for a, _ in pairs}), sorted({s for _, s in pairs}))
    good = sum(1 for a, s in pairs if mapping.get(a) == s)
    return good / len(truth), lost


def compare(truth_data: dict, data: dict, lo: float, hi: float) -> dict:
    truth = timed_tokens(truth_data, lo, hi)
    hyp = timed_tokens(data, lo, hi)
    hyp.sort(key=lambda x: x[1])
    ops = align([w for w, _, _ in truth], [w for w, _, _ in hyp])
    count = {k: sum(1 for o in ops if o[0] == k) for k in ("ok", "sub", "del", "ins")}
    n = max(1, len(truth))
    acc, lost = speaker_accuracy(truth, hyp)
    return {"n": len(truth), "wer": (count["sub"] + count["del"] + count["ins"]) / n, **count,
            "spk": acc, "lost": lost, "ops": ops}


def find_autos(folder: Path, base: str) -> list[Path]:
    """.auto.json всех моделей записи base (без «base.v2» и других записей с тем же началом)."""
    return [r.path(results.AUTO) for r in results.find(folder, base, results.AUTO)]


def label(data: dict) -> str:
    p = data.get("params", {})
    asr, model = p.get("asr") or "whisper", p.get("model")
    return f"{asr} {model}" if asr == "whisper" and model else asr


def main() -> int:
    ap = argparse.ArgumentParser(description="Сравнение моделей распознавания против выправленного эталона")
    ap.add_argument("review", help="выправленный .review.json")
    ap.add_argument("--from", dest="lo", type=float, default=0.0, help="начало окна сравнения, с")
    ap.add_argument("--to", dest="hi", type=float, default=float("inf"), help="конец окна (что выправлено), с")
    ap.add_argument("--times", help="файл «модель<TAB>секунды» с полным временем прогонов")
    ap.add_argument("--show", type=int, default=15, help="сколько самых частых расхождений показать на модель")
    ap.add_argument("--no-log", action="store_true", help="не дописывать calibration/bench.md")
    args = ap.parse_args()

    js = Path(args.review)
    truth = json.loads(js.read_text(encoding="utf-8"))
    base = results.recording_stem(js, truth)
    parsed = results.parse(js)
    autos = find_autos(parsed[0].folder if parsed else js.parent, base)
    if not autos:
        raise SoykaError(f"У записи {base} нет <модель>\\{results.SERVICE_DIR}\\{base}{results.AUTO}: "
                         f"их пишет transcribe.bat --speakers")
    times = {}
    if args.times:
        for line in Path(args.times).read_text(encoding="utf-8-sig").splitlines():
            k, _, v = line.partition("\t")
            try:
                times[k.strip()] = float(v.split()[0].replace(",", "."))
            except (ValueError, IndexError):
                if line.strip():
                    print(f"--times: строка не разобрана, нужно «модель<TAB>секунды»: {line!r}")
    words = [w for tr in truth["turns"] for w in tr["words"]]
    if not words:
        raise SoykaError(f"В {js.name} нет ни одного слова: сравнивать не с чем")
    hi = min(args.hi, max(w["e"] for w in words) + 1)
    span = f"{args.lo:.0f}–{hi:.0f} с"

    rows = [f"### модели {datetime.now():%Y-%m-%d %H:%M} {base}, окно {span}, эталон {js.name}", "",
            "| модель | WER | замены / пропуски / лишние | роли верно | без соседа | текст, с | весь прогон, с |",
            "|---|---|---|---|---|---|---|"]
    details = []
    for p in autos:
        data = json.loads(p.read_text(encoding="utf-8"))
        r = compare(truth, data, args.lo, hi)
        name = label(data)
        p_ = data.get("params", {})
        t = times.get(name, times.get(p_.get("asr") or "whisper"))
        text_sec = p_.get("text_sec")
        rows.append(f"| {name} | {r['wer']:.1%} | {r['sub']} / {r['del']} / {r['ins']} | {r['spk']:.1%} "
                    f"| {r['lost']} | {text_sec if text_sec is not None else '–'} | {f'{t:.0f}' if t else '–'} |")
        diff = {}
        for op, a, b in r["ops"]:
            if op != "ok":
                key = f"{a or '∅'} → {b or '∅'}"
                diff[key] = diff.get(key, 0) + 1
        top = sorted(diff.items(), key=lambda kv: -kv[1])[: args.show]
        details.append(f"{name}: " + "; ".join(f"{k} ×{v}" if v > 1 else k for k, v in top))
    words_n = compare(truth, truth, args.lo, hi)["n"]
    text = "\n".join(rows) + f"\n\nСлов в эталоне в окне: {words_n}.\n"
    print(text)
    print("Частые расхождения (эталон → модель):")
    print("\n".join(details))
    if not args.no_log:
        calib = places.calibration()
        calib.mkdir(parents=True, exist_ok=True)
        with open(calib / "bench.md", "a", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"\nЗаписано в {calib / 'bench.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(errors.cli(main))
