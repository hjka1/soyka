"""Кто говорит – по голосу, пока идёт запись (текст на ходу).

У каждой закреплённой фразы снимается отпечаток голоса (TitaNet, как в разметке после записи), и
фраза достаётся участнику встречи:
- к уже звучавшему участнику, если голос похож на его средний голос (JOIN);
- к человеку из «Людей», если голос похож на сохранённый (NAME_SIM): участник сразу с именем;
- иначе – новый участник «Спикер N».
Фразы короче MIN_SEC голос не определяют: остаются за предыдущим говорящим того же источника.
Участник без имени получает имя позже, когда его средний голос станет похож на сохранённый.

Пользователь правит участников (панель в диктофоне): добавить, переименовать, объединить. Объединённый
участник остаётся «псевдонимом» другого: старые фразы подписываются новым именем без перебора фраз.
Номер 0 – пользователь в созвоне: всё сказанное в микрофон его, голос не сравнивается.

Замер на проверочной записи (одна комната, 3 человека, 50 фраз): средний голос и JOIN 0,55 – 84,8% слов с верным
говорящим (потолок 90,9%: в 8 фразах говорят двое; разметка всей записи после «Стоп» – 80,8%). При 0,5
итог зависел от мелочей звука (другой пересчёт 48 -> 16 кГц: 74,5% и лишний участник), при 0,55 – нет.
Фраза против сохранённого голоса при 0,6 – своего узнаёт в 19 из 24, чужим именем – 2 из 48.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

import numpy as np

import places

JOIN = 0.55  # сходство со средним голосом участника: тот же человек (0,5 – на краю: см. замер)
NAME_SIM = 0.6  # сходство с сохранённым голосом: подписать именем из «Людей»
MIN_SEC = 1.5  # с: короче – голос не определяется
KEEP = 30  # отпечатков на участника для среднего голоса: последние
ME = 0  # номер пользователя в созвоне


@dataclass
class Voice:
    id: int
    name: str = ""  # пусто – «Спикер N»
    num: int = 0  # N в «Спикер N»
    embs: list = field(default_factory=list)
    profile: np.ndarray | None = None  # сохранённый голос (n, d) из «Людей»
    user: bool = False  # имя дал или подтвердил пользователь: голос потом пополнит его профиль
    added: bool = False  # добавлен пользователем вручную
    phrases: int = 0
    me: bool = False

    def mean(self) -> np.ndarray | None:
        if not self.embs:
            return None
        m = np.mean(self.embs, axis=0)
        return m / (np.linalg.norm(m) + 1e-9)


class Voices:
    """Участники одной записи. Методы зовут поток текста на ходу (assign) и окно (add, rename, merge):
    всё под одним замком."""

    def __init__(self, profiles: dict[str, np.ndarray] | None = None, me: str = "", name_sim: float = NAME_SIM):
        """name_sim – настройка «Сходство с голосом» (та же, что у разметки после записи)."""
        self.name_sim = name_sim
        self.lock = threading.RLock()
        self.profiles = {k: np.atleast_2d(v) for k, v in (profiles or {}).items()}
        self.me = me
        self.voices: dict[int, Voice] = {}
        self.alias: dict[int, int] = {}  # объединённый -> в кого
        self.exclude: set[str] = set()  # чьи голоса не искать (в созвоне – пользователь)
        self.touched = False  # пользователь правил участников: их число – подсказка разметке после «Стоп»
        self._next_id, self._next_num = 1, 1

    # ---------------------------------------------------------------- режим
    def call_mode(self) -> None:
        """Созвон: микрофон – пользователь (номер ME), по голосу – только собеседники."""
        with self.lock:
            if ME not in self.voices:
                self.voices[ME] = Voice(ME, self.me or places.word("Я", "Me"), me=True, user=True)
            if self.me:
                self.exclude.add(self.me.lower())

    # ---------------------------------------------------------------- из потока текста на ходу
    def assign(self, emb: np.ndarray | None) -> int | None:
        """Отпечаток фразы -> номер участника (None – голоса нет: фраза короткая)."""
        if emb is None:
            return None
        with self.lock:
            best, margin = None, 0.0
            for v in self._live():
                if v.id == ME:
                    continue
                m = -1.0
                mean = v.mean()
                if mean is not None:
                    m = float(mean @ emb) - JOIN
                if v.profile is not None:
                    m = max(m, float((v.profile @ emb).max()) - self.name_sim)
                if m >= 0 and (best is None or m > margin):
                    best, margin = v, m
            for name, prof in self._free_profiles():
                m = float((prof @ emb).max()) - self.name_sim
                if m >= 0 and (best is None or m > margin):
                    best, margin = name, m
            if isinstance(best, str):
                v = self._new(name=best, profile=self.profiles[best])
            elif best is None:
                v = self._new(num=self._take_num())
            else:
                v = best
            v.embs = (v.embs + [emb])[-KEEP:]
            v.phrases += 1
            if not v.name and len(v.embs) >= 2:  # голос набрался: может, это кто-то из «Людей»
                mean = v.mean()
                cands = [(float((p @ mean).max()), n) for n, p in self._free_profiles()]
                if cands and max(cands)[0] >= self.name_sim:
                    v.name = max(cands)[1]
                    v.profile = self.profiles[v.name]
            return v.id

    # ---------------------------------------------------------------- из окна
    def add(self, name: str) -> int:
        """Участник по имени, пока без речи; человек из «Людей» – с его сохранённым голосом."""
        name = name.strip()
        with self.lock:
            self.touched = True
            for v in self._live():
                if v.name.lower() == name.lower():
                    return v.id
            v = self._new(name=name, profile=self._profile(name))
            v.user = v.added = True
            if self.me and name.lower() == self.me.lower():
                v.me = True
            return v.id

    def rename(self, vid: int, name: str) -> int:
        """Новое имя участнику; такое имя уже у другого – это один человек: объединить. -> номер итога."""
        name = name.strip()
        with self.lock:
            vid = self.resolve(vid)
            v = self.voices.get(vid)
            if v is None or v.id == ME or not name:
                return vid
            self.touched = True
            for other in self._live():
                if other.id != vid and other.name.lower() == name.lower():
                    self.merge(vid, other.id)
                    return other.id
            v.name, v.user = name, True
            v.profile = self._profile(name)
            v.me = bool(self.me) and name.lower() == self.me.lower()
            return vid

    def merge(self, src: int, dst: int) -> None:
        """src – тот же человек, что dst: фразы src подписываются как dst, голос копится вместе."""
        with self.lock:
            src, dst = self.resolve(src), self.resolve(dst)
            if src == dst or src == ME or src not in self.voices or dst not in self.voices:
                return
            self.touched = True
            a, b = self.voices.pop(src), self.voices[dst]
            b.embs = (b.embs + a.embs)[-KEEP:]
            b.phrases += a.phrases
            b.user = True
            if not b.name and a.name:
                b.name, b.profile, b.me = a.name, a.profile, a.me
            self.alias[src] = dst

    def remove(self, vid: int) -> bool:
        """Убрать участника, у которого ещё нет фраз (добавили лишнего)."""
        with self.lock:
            v = self.voices.get(self.resolve(vid))
            if v is None or v.phrases or v.id == ME:
                return False
            del self.voices[v.id]
            self.touched = True
            return True

    # ---------------------------------------------------------------- чтение
    def resolve(self, vid: int | None) -> int | None:
        with self.lock:
            seen = set()
            while vid in self.alias and vid not in seen:
                seen.add(vid)
                vid = self.alias[vid]
            return vid

    def label(self, vid: int | None) -> str:
        with self.lock:
            v = self.voices.get(self.resolve(vid)) if vid is not None else None
            if v is None:
                return ""
            return v.name or f"{places.word('Спикер', 'Speaker')} {v.num}"

    def rows(self) -> list[dict]:
        """Участники для панели окна (пользователь – первым) и подписи всех номеров, объединённых тоже."""
        with self.lock:
            vs = sorted(self._live(), key=lambda v: (not v.me, v.id))
            return [{"id": v.id, "label": self.label(v.id), "named": bool(v.name), "me": v.me, "phrases": v.phrases,
                     "known": v.profile is not None, "fixed": v.id == ME} for v in vs]

    def labels(self) -> dict[int, str]:
        with self.lock:
            return {k: self.label(k) for k in [*self.voices, *self.alias]}

    def table(self) -> dict:
        """Для .live.json: участники с настоящими именами по номерам (объединённые – номером итога)."""
        with self.lock:
            return {str(k): {"name": self.voices[self.resolve(k)].name, "user": self.voices[self.resolve(k)].user,
                             "me": self.voices[self.resolve(k)].me}
                    for k in [*self.voices, *self.alias] if self.resolve(k) in self.voices}

    def people(self) -> list[str]:
        """Кого ждать в расшифровке (окно пометит ненайденных): если пользователь добавлял участников
        сам – все участники с именем и он сам (с микрофоном он в каждой записи); иначе пусто."""
        with self.lock:
            if not any(v.added for v in self._live()):
                return []
            out = [v.name for v in sorted(self._live(), key=lambda v: (not v.me, v.id)) if v.name]
            if self.me and self.me.lower() not in {n.lower() for n in out}:
                out.insert(0, self.me)
            return list(dict.fromkeys(out))

    def count(self) -> int:
        """Сколько участников говорило (с пользователем)."""
        with self.lock:
            return sum(1 for v in self._live() if v.phrases or v.id == ME)

    # ---------------------------------------------------------------- внутреннее
    def _live(self) -> list[Voice]:
        return list(self.voices.values())

    def _free_profiles(self):
        taken = {v.name.lower() for v in self._live() if v.name}
        return [(n, p) for n, p in self.profiles.items() if n.lower() not in taken and n.lower() not in self.exclude]

    def _profile(self, name: str) -> np.ndarray | None:
        for n, p in self.profiles.items():
            if n.lower() == name.lower() and n.lower() not in self.exclude:
                return p
        return None

    def _take_num(self) -> int:
        n, self._next_num = self._next_num, self._next_num + 1
        return n

    def _new(self, name: str = "", num: int = 0, profile: np.ndarray | None = None) -> Voice:
        v = Voice(self._next_id, name, num, profile=profile)
        v.me = bool(self.me) and name.lower() == self.me.lower()
        self.voices[v.id] = v
        self._next_id += 1
        return v


def embedder(models_dir, threads: int):
    """Отпечаток голоса фразы (16 кГц) – тем же TitaNet, что разметка после записи."""
    import speakers

    ext = speakers.extractor(threads, models_dir)

    def embed(x: np.ndarray) -> np.ndarray | None:
        if len(x) < MIN_SEC * 16000:
            return None
        return speakers.embed(ext, 16000, [x])

    return embed
