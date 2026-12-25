//! Кто говорит – по голосу, пока идёт запись (live_voices.py): фраза достаётся участнику с похожим голосом, человеку из
//! «Людей» или новому «Спикеру N». Замеры, из которых взяты пороги, – в live_voices.py.
use std::sync::{Mutex, MutexGuard};

use serde_json::{json, Map, Value};

use crate::people::{dot, same_name, Voices as Saved};

const JOIN: f32 = 0.55; // сходство со средним голосом участника: тот же человек
const KEEP: usize = 30; // последних отпечатков для среднего голоса
/// Номер пользователя в созвоне: всё сказанное в микрофон – его.
pub const ME: usize = 0;

type Rows = Vec<Vec<f32>>;

#[derive(Default)]
struct Voice {
    id: usize,
    name: String, // пусто – «Спикер N»
    num: usize,
    embs: Rows,
    profile: Option<Rows>, // сохранённый голос из «Людей»
    user: bool,            // имя дал или подтвердил пользователь
    added: bool,           // добавлен вручную
    phrases: usize,
    me: bool,
}

impl Voice {
    fn mean(&self) -> Option<Vec<f32>> {
        let n = self.embs.len() as f32;
        let mut m = vec![0.0; self.embs.first()?.len()];
        self.embs.iter().for_each(|e| m.iter_mut().zip(e).for_each(|(a, b)| *a += b / n));
        let norm = dot(&m, &m).sqrt() + 1e-9;
        Some(m.into_iter().map(|v| v / norm).collect())
    }
}

fn best(rows: &Rows, e: &[f32]) -> f32 {
    rows.iter().map(|r| dot(r, e)).fold(f32::MIN, f32::max)
}

struct State {
    name_sim: f32,
    profiles: Saved,
    me: String,
    voices: Vec<Voice>,
    alias: Vec<(usize, usize)>, // объединённый -> в кого
    call: bool,                 // созвон: голос пользователя среди собеседников не искать
    touched: bool,
    next_id: usize,
    next_num: usize,
}

/// Участники одной записи: их меняют и поток текста на ходу, и окно.
pub struct Voices(Mutex<State>);

impl Voices {
    pub fn new(profiles: Saved, me: &str, name_sim: f64) -> Self {
        Self(Mutex::new(State { name_sim: name_sim as f32, profiles, me: me.into(), voices: vec![], alias: vec![], call: false, touched: false, next_id: 1, next_num: 1 }))
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Созвон: микрофон – пользователь, по голосу – только собеседники.
    pub fn call_mode(&self) {
        let mut s = self.state();
        if s.at(ME).is_none() {
            let name = if s.me.is_empty() { crate::places::word("Я", "Me").into() } else { s.me.clone() };
            s.voices.push(Voice { id: ME, name, me: true, user: true, ..Default::default() });
        }
        s.call = !s.me.is_empty();
    }

    /// Отпечаток фразы -> номер участника.
    pub fn assign(&self, e: Vec<f32>) -> usize {
        let mut s = self.state();
        enum Who { Known(usize), Saved(usize) }
        let mut found: Option<(Who, f32)> = None;
        let mut better = |who: Who, m: f32| if m >= 0.0 && found.as_ref().is_none_or(|f| m > f.1) { found = Some((who, m)) };
        for (i, v) in s.voices.iter().enumerate().filter(|(_, v)| v.id != ME) {
            let own = v.mean().map_or(-1.0, |m| dot(&m, &e) - JOIN);
            better(Who::Known(i), v.profile.as_ref().map_or(own, |p| own.max(best(p, &e) - s.name_sim)));
        }
        for i in s.free() {
            better(Who::Saved(i), best(&s.profiles[i].1, &e) - s.name_sim);
        }
        let i = match found {
            Some((Who::Known(i), _)) => i,
            Some((Who::Saved(i), _)) => {
                let (name, profile) = s.profiles[i].clone();
                s.create(&name, 0, Some(profile))
            }
            None => {
                let n = s.next_num;
                s.next_num += 1;
                s.create("", n, None)
            }
        };
        let v = &mut s.voices[i];
        v.embs.push(e);
        v.embs.drain(..v.embs.len().saturating_sub(KEEP));
        v.phrases += 1;
        if v.name.is_empty() && v.embs.len() >= 2 { // голос набрался: может, это кто-то из «Людей»
            let mean = v.mean().unwrap();
            let top = s.free().into_iter().map(|p| (best(&s.profiles[p].1, &mean), p)).max_by(|a, b| a.0.total_cmp(&b.0));
            if let Some((_, p)) = top.filter(|t| t.0 >= s.name_sim) {
                let (name, profile) = s.profiles[p].clone();
                (s.voices[i].name, s.voices[i].profile) = (name, Some(profile));
            }
        }
        s.voices[i].id
    }

    /// Запись началась: голоса и имя «Я» – какие сейчас, а не когда открыли панель. Кого добавили заранее – остаётся.
    pub fn refresh(&self, profiles: Saved, me: &str) {
        let mut s = self.state();
        (s.profiles, s.me) = (profiles, me.into());
        for i in 0..s.voices.len() {
            let name = s.voices[i].name.clone();
            let (profile, mine) = (s.profile(&name).filter(|_| !name.is_empty()), !me.is_empty() && same_name(&name, me));
            (s.voices[i].profile, s.voices[i].me) = (profile, mine);
        }
    }

    /// Участник по имени, пока без речи.
    pub fn add(&self, name: &str) {
        let mut s = self.state();
        s.touched = true;
        if !s.voices.iter().any(|v| same_name(&v.name, name)) {
            let profile = s.profile(name);
            let i = s.create(name, 0, profile);
            (s.voices[i].user, s.voices[i].added) = (true, true);
        }
    }

    /// Новое имя; такое имя уже у другого – это один человек: объединить.
    pub fn rename(&self, id: usize, name: &str) {
        let mut s = self.state();
        let id = s.resolve(id);
        if id == ME || name.is_empty() || s.at(id).is_none() {
            return;
        }
        s.touched = true;
        if let Some(other) = s.voices.iter().find(|v| v.id != id && same_name(&v.name, name)).map(|v| v.id) {
            return s.merge(id, other);
        }
        let (profile, me) = (s.profile(name), !s.me.is_empty() && same_name(name, &s.me));
        let i = s.at(id).unwrap();
        let v = &mut s.voices[i];
        (v.name, v.user, v.profile, v.me) = (name.into(), true, profile, me);
    }

    /// src – тот же человек, что dst.
    pub fn merge(&self, src: usize, dst: usize) {
        self.state().merge(src, dst);
    }

    /// Убрать участника, пока он не говорил.
    pub fn remove(&self, id: usize) {
        let mut s = self.state();
        let id = s.resolve(id);
        if let Some(i) = s.at(id).filter(|&i| s.voices[i].phrases == 0 && id != ME) {
            s.voices.remove(i);
            s.touched = true;
        }
    }

    pub fn label(&self, id: usize) -> String {
        self.state().label(id)
    }

    /// Участники для панели (пользователь – первым) и подписи всех номеров, объединённых тоже.
    pub fn panel(&self) -> Value {
        let s = self.state();
        let rows: Vec<Value> = s.sorted().map(|v| json!({"id": v.id, "label": s.label(v.id), "named": !v.name.is_empty(), "me": v.me, "phrases": v.phrases,
                                                         "known": v.profile.is_some(), "fixed": v.id == ME})).collect();
        json!({"rows": rows, "labels": s.each_id(|id| Some(json!(s.label(id))))})
    }

    /// Для .live.json: участники по номерам, объединённые – под номером итога.
    pub fn table(&self) -> Value {
        let s = self.state();
        json!(s.each_id(|id| {
            let v = &s.voices[s.at(s.resolve(id))?];
            Some(json!({"name": v.name, "user": v.user, "me": v.me}))
        }))
    }

    /// Пользователь правил участников: (сколько их говорило – подсказка разметке, кого ждать в расшифровке).
    pub fn wanted(&self) -> Option<(i64, Vec<String>)> {
        let s = self.state();
        let spoke = s.voices.iter().filter(|v| v.phrases > 0 || v.id == ME).count() as i64;
        let mut names: Vec<String> = vec![];
        if s.voices.iter().any(|v| v.added) { // добавлял сам – ждать всех, кто с именем, и его самого
            names = s.sorted().filter(|v| !v.name.is_empty()).map(|v| v.name.clone()).collect();
            if !s.me.is_empty() && !names.iter().any(|n| same_name(n, &s.me)) {
                names.insert(0, s.me.clone());
            }
        }
        s.touched.then_some((spoke, names))
    }
}

impl State {
    fn at(&self, id: usize) -> Option<usize> {
        self.voices.iter().position(|v| v.id == id)
    }

    fn resolve(&self, mut id: usize) -> usize {
        while let Some(a) = self.alias.iter().find(|a| a.0 == id) { // кругов нет: объединённый из списка убран
            id = a.1;
        }
        id
    }

    fn label(&self, id: usize) -> String {
        self.at(self.resolve(id)).map(|i| &self.voices[i]).map_or(String::new(), |v| if v.name.is_empty() { crate::speakers::nameless(v.num) } else { v.name.clone() })
    }

    fn sorted(&self) -> impl Iterator<Item = &Voice> {
        let mut all: Vec<&Voice> = self.voices.iter().collect();
        all.sort_by_key(|v| (!v.me, v.id));
        all.into_iter()
    }

    fn each_id(&self, value: impl Fn(usize) -> Option<Value>) -> Map<String, Value> {
        self.voices.iter().map(|v| v.id).chain(self.alias.iter().map(|a| a.0)).filter_map(|id| Some((id.to_string(), value(id)?))).collect()
    }

    fn hidden(&self, name: &str) -> bool {
        self.call && same_name(name, &self.me)
    }

    /// Сохранённые голоса, которых среди участников ещё нет.
    fn free(&self) -> Vec<usize> {
        (0..self.profiles.len()).filter(|&i| {
            let name = &self.profiles[i].0;
            !self.hidden(name) && !self.voices.iter().any(|v| same_name(&v.name, name))
        }).collect()
    }

    fn profile(&self, name: &str) -> Option<Rows> {
        self.profiles.iter().find(|p| same_name(&p.0, name) && !self.hidden(name)).map(|p| p.1.clone())
    }

    fn create(&mut self, name: &str, num: usize, profile: Option<Rows>) -> usize {
        let me = !self.me.is_empty() && same_name(name, &self.me);
        self.voices.push(Voice { id: self.next_id, name: name.into(), num, profile, me, ..Default::default() });
        self.next_id += 1;
        self.voices.len() - 1
    }

    fn merge(&mut self, src: usize, dst: usize) {
        let (src, dst) = (self.resolve(src), self.resolve(dst));
        let (Some(i), Some(_)) = (self.at(src), self.at(dst)) else { return };
        if src == dst || src == ME {
            return;
        }
        self.touched = true;
        let a = self.voices.remove(i);
        let i = self.at(dst).unwrap();
        let b = &mut self.voices[i];
        b.embs.extend(a.embs);
        b.embs.drain(..b.embs.len().saturating_sub(KEEP));
        b.phrases += a.phrases;
        b.user = true;
        if b.name.is_empty() && !a.name.is_empty() {
            (b.name, b.profile, b.me) = (a.name, a.profile, a.me);
        }
        self.alias.push((src, dst));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v(x: f32, y: f32) -> Vec<f32> {
        let n = (x * x + y * y).sqrt();
        vec![x / n, y / n]
    }

    #[test]
    fn participants_are_merged_added_and_removed() {
        let s = Voices::new(vec![], "", 0.6);
        let (a, b, c) = (s.assign(v(1.0, 0.0)), s.assign(v(0.0, 1.0)), s.assign(v(-1.0, 0.0)));
        assert_eq!(s.wanted(), None); // пользователь ничего не правил
        s.rename(a, "Анна");
        s.merge(b, a);
        s.merge(c, b); // уже объединённый – к тому, в кого объединили
        assert_eq!([a, b, c].map(|k| s.label(k)), ["Анна", "Анна", "Анна"]);
        assert_eq!((s.assign(v(0.0, 1.0)), s.panel()["rows"][0]["phrases"].clone()), (a, json!(4)));
        s.merge(a, a);
        s.remove(a); // говорил – не убрать
        s.add("Пётр");
        s.add("пётр");
        assert_eq!(s.panel()["rows"].as_array().unwrap().len(), 2);
        let petr = s.panel()["rows"][1]["id"].as_u64().unwrap() as usize;
        s.remove(petr);
        assert_eq!(s.wanted(), Some((1, vec![])));
    }

    #[test]
    fn phrases_go_to_the_closest_voice_and_names_come_later() {
        let s = Voices::new(vec![("Анна".into(), vec![v(1.0, 0.0)]), ("Я-сам".into(), vec![v(0.0, 1.0)])], "Я-сам", 0.95);
        assert_eq!((s.assign(v(1.0, 0.5)), s.label(1)), (1, "Спикер 1".into())); // на Анну похож, но мало
        assert_eq!((s.assign(v(1.0, -0.1)), s.label(1)), (1, "Анна".into())); // средний голос набрался
        assert_eq!((s.assign(v(-1.0, 0.2)), s.label(2)), (2, "Спикер 2".into()));
        s.rename(2, "анна"); // то же имя – тот же человек
        assert_eq!((s.label(2), s.panel()["rows"].as_array().unwrap().len()), ("Анна".into(), 1));
        assert_eq!(s.table()["2"]["name"], "Анна");
        assert_eq!(s.wanted(), Some((1, vec![])));
        s.add("Пётр");
        assert_eq!(s.wanted(), Some((1, vec!["Я-сам".into(), "Анна".into(), "Пётр".into()])));
    }

    #[test]
    fn in_a_call_the_user_is_only_the_microphone() {
        let s = Voices::new(vec![("Я-сам".into(), vec![v(0.0, 1.0)])], "Я-сам", 0.6);
        s.call_mode();
        assert_eq!((s.assign(v(0.0, 1.0)), s.label(1), s.label(ME)), (1, "Спикер 1".into(), "Я-сам".into()));
    }
}
