"""Люди: сохранённые голоса (voices/<имя>.npy, папка – places.voices()), правило имени, пополнение голоса.

Распознавание, правки, диктофон и окно работают с голосами только отсюда. Голос – до KEEP образцов
(отпечатков TitaNet) с разных записей. Имя человека – имя файла его голоса: знаки, запрещённые в именах
файлов, и имена устройств Windows нельзя; «Анна» и «анна» на Windows – один файл, поэтому имена людей
сравниваются без учёта регистра.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

import places
import results

SAME_PERSON = 0.55  # ниже этого новый образец под старым именем – другой человек или ошибка: не записывать
REPEAT = 0.98  # выше – тот же образец ещё раз (запись распознали или применили заново): не копить одинаковые
KEEP = 8  # образцов на человека, старые вытесняются


def name_error(name: str) -> str:
    """Ошибка в имени человека или "". Точка в конце имени файлу голоса не мешает («Анна К.»)."""
    if not name.strip():
        return "Имя не может быть пустым"
    if results.BAD_CHARS.search(name):
        return 'В имени нельзя \\ / : * ? " < > |'
    if results.RESERVED.fullmatch(name):
        return f"«{name}» – имя устройства Windows, так назвать нельзя"
    if len(name) > 200:
        return "Слишком длинное имя"
    return ""


def _file(name: str) -> Path | None:
    """Файл голоса; None – имя не отсюда (с «..» или «/»)."""
    d = places.voices()
    p = d / f"{name}.npy"
    return p if p.parent == d else None


def has(name: str) -> bool:
    p = _file(name)
    return p is not None and p.exists()


def load() -> dict[str, np.ndarray]:
    """Имя -> матрица (n, d) образцов голоса. Испорченный файл пропускается: остальные голоса нужнее."""
    d = places.voices()
    out = {}
    for p in sorted(d.glob("*.npy")) if d.is_dir() else []:
        try:
            out[p.stem] = np.atleast_2d(np.load(p))
        except Exception:  # noqa: BLE001 – пустой или обрезанный .npy (EOFError и др.)
            continue
    return out


def listing() -> list[tuple[str, int]]:
    """(имя, образцов голоса) по алфавиту. Испорченный файл не мешает остальным."""
    d = places.voices()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.npy"), key=lambda p: p.stem.lower()):
        try:
            out.append((p.stem, len(np.atleast_2d(np.load(p)))))
        except Exception:  # noqa: BLE001 – пустой или обрезанный .npy (EOFError и др.)
            continue
    return out


def rows(me: str) -> list[dict]:
    """Люди для окна: [{"name", "n" – образцов, "me"}]; «Я» – первым, даже пока его голоса нет."""
    saved = listing()
    out = [{"name": n, "n": k, "me": False} for n, k in saved if n.lower() != me.lower()]
    if me:
        out.insert(0, {"name": me, "n": next((k for n, k in saved if n.lower() == me.lower()), 0), "me": True})
    return out


def delete(name: str) -> bool:
    """Удалить голос. False – такого не было."""
    p = _file(name)
    if p is None or not p.exists():
        return False
    p.unlink()
    return True


def rename(old: str, new: str) -> None:
    """Голос – под новым именем. Голоса не было – ничего не делать; под новым именем уже другой
    голос – FileExistsError (двух людей не смешивать)."""
    src, dst = _file(old), _file(new)
    if src is None or dst is None or not src.exists():
        return
    if dst.exists() and old.lower() != new.lower():
        raise FileExistsError(new)
    src.rename(dst)


def similarity(name: str, emb: np.ndarray, saved: dict[str, np.ndarray] | None = None) -> float | None:
    """Сходство образца с голосом name (лучшее по его образцам, имя без учёта регистра); None – голоса нет."""
    saved = load() if saved is None else saved
    prof = next((v for k, v in saved.items() if k.casefold() == name.casefold()), None)
    return None if prof is None else float((prof @ emb).max())


def learn(name: str, emb: np.ndarray, trust: bool = False,
          saved: dict[str, np.ndarray] | None = None) -> tuple[str, str]:
    """Пополнить голос образцом. Не похож на прежние – не записывать, если не trust (человек подтвердил,
    что это тот же); почти такой же уже есть – не копить. saved – уже загруженные голоса (load()).
    -> (итог, что сказать): итог – "new" (новый голос), "added", "repeat", "unlike" или "bad" (имя нельзя)."""
    err = name_error(name)
    p = _file(name)
    if err or p is None:
        return "bad", f"голос не записан: {err or 'имя нельзя'}"
    score = similarity(name, emb, saved)
    if score is not None:
        if score < SAME_PERSON and not trust:
            return "unlike", (f"не похож на сохранённый (сходство {score:.2f}), не записан. Другой человек "
                              f"с тем же именем? Удалите его голос в «Людях», если голос устарел")
        if score > REPEAT:
            return "repeat", "такой образец уже есть"
    p.parent.mkdir(parents=True, exist_ok=True)
    old = np.atleast_2d(np.load(p)) if p.exists() else np.zeros((0, emb.shape[0]), dtype=np.float32)
    kept = np.vstack([old, emb[None, :]])[-KEEP:]
    np.save(p, kept)
    if score is None:
        return "new", "новый голос"
    return "added", f"добавлен образец (сходство {score:.2f}), образцов {len(kept)}"
