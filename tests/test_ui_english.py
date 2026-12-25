"""Английский язык окна: у каждой русской фразы страницы есть перевод в ui/en.js, и все фразы проходят через T()."""
import re
from html.parser import HTMLParser
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "ui"
CYR = re.compile("[а-яёА-ЯЁ]")
# данные, а не надписи: имена этапов и пометка в файле правок; языки названы на себе
DATA = {"Подготовка аудио", "Распознавание", "Разметка голосов", "Уточнение голосов", "проверить", "Русский"}


def template(s: str, i: int, out: list, tagged: bool) -> int:
    """Строка в обратных кавычках с места i: фраза (вместо кода – {}) – в out; код внутри – своим чередом."""
    text, i = "", i + 1
    while s[i] != "`":
        if s[i] == "\\":
            text, i = text + s[i + 1], i + 2
        elif s.startswith("${", i):
            text, i = text + "{}", code(s, i + 2, out, "}")
        else:
            text, i = text + s[i], i + 1
    if CYR.search(text):
        out.append((text, tagged))
    return i + 1


def code(s: str, i: int, out: list, end: str = "") -> int:
    """Собрать русские строки кода с места i: (фраза, стоит ли в T)."""
    depth = 0
    while i < len(s):
        c = s[i]
        if c == end and not depth:
            return i + 1
        depth += (c == "{") - (c == "}")
        if s.startswith("//", i):
            i = s.find("\n", i) if "\n" in s[i:] else len(s)
        elif s.startswith("/*", i):
            i = s.index("*/", i) + 2
        elif c == "/" and re.search(r"(^|[(,=:\[!&|?{};>])\s*$", s[max(0, i - 20):i]):  # регулярное выражение
            i += re.match(r"/(?:\\.|\[(?:\\.|[^\]])*\]|[^/\\])+/", s[i:]).end()
        elif c in "\"'":
            lit = re.match(rf"{c}((?:\\.|[^{c}\\])*){c}", s[i:])
            text = re.sub(r"\\u([0-9a-f]{4})", lambda m: chr(int(m[1], 16)), lit[1])
            if CYR.search(text):
                out.append((text, s[max(0, i - 2):i] in ("T(",)))
            i += lit.end()
        elif c == "`":
            i = template(s, i, out, s[i - 1] == "T")
        else:
            i += 1
    return i


def english() -> dict[str, str]:
    body = (UI / "en.js").read_text(encoding="utf-8")
    pairs = re.findall(r'^  "((?:\\.|[^"\\])*)": "((?:\\.|[^"\\])*)",$', body, re.M)
    fix = lambda t: re.sub(r"\\u([0-9a-f]{4})", lambda m: chr(int(m[1], 16)), t).replace('\\"', '"').replace("\\\\", "\\")  # noqa: E731
    assert len({k for k, _ in pairs}) == len(pairs), "фраза переведена дважды"
    return {fix(k): fix(v) for k, v in pairs}


class Words(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.skip = [], False

    def handle_starttag(self, tag, attrs):
        self.skip = tag in ("script", "style")
        self.found += [v for k, v in attrs if v and k in ("aria-label", "data-tip", "placeholder")]

    def handle_endtag(self, tag):
        self.skip = False

    def handle_data(self, data):
        if not self.skip:
            self.found.append(data)


def phrases() -> tuple[set[str], set[str]]:
    """-> (фразы страницы, фразы мимо T)"""
    ready, bare = set(), set()
    for p in UI.glob("*.js"):
        if p.name in ("en.js", "i18n.js", "motion.js"):
            continue
        out: list = []
        code(p.read_text(encoding="utf-8"), 0, out)
        for text, wrapped in out:
            (ready if wrapped or p.name == "soyka-ui.js" else bare).add(text.strip())
    w = Words()
    w.feed((UI / "app.html").read_text(encoding="utf-8"))
    return ready | {t.strip() for t in w.found if CYR.search(t)}, bare - DATA


def test_every_phrase_goes_through_the_dictionary():
    assert not phrases()[1]


def test_every_phrase_has_english():
    en = english()
    assert not sorted(phrases()[0] - set(en))


def test_translation_keeps_the_places_for_values():
    for ru, en in english().items():
        assert not CYR.search(en), ru
        got = re.findall(r"\{(\d?)\}", en)
        n = ru.count("{}")
        assert all(int(k) <= n for k in got if k) if any(got) else len(got) == n, ru
