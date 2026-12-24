//! Роли без моделей: кто пользователь, чьи голоса сверять, подсказки с хода (test_core.py, test_split.py).
use std::path::Path;
use std::sync::Arc;

use anyhow::Result;
use serde_json::{json, Value};

use crate::people::Voices;
use crate::pipeline::{Report, Stop};
use crate::speakers::{run_with, Ask, Ear, Roles, Seg};
use crate::{Src, Word, SR};

struct Quiet;
impl Report for Quiet {
    fn stage(&mut self, _: &str) {}
    fn update(&mut self, _: f64, _: f64, _: &str) {}
    fn note(&mut self, _: &str) {}
    fn end(&mut self, _: &str) {}
    fn fail(&mut self, _: &str) {}
}

/// Разметка и голоса – заранее известные.
#[derive(Default)]
struct Told {
    segs: Vec<(f64, f64, usize)>,
    print: Vec<f32>,
    asked: Vec<i64>, // сколько голосов просили найти
    prints: usize,
}

impl Ear for Told {
    fn diarize(&mut self, _: &[f32], _: &Ask, clusters: i64, _: &mut dyn Report, _: &Arc<Stop>) -> Result<Vec<Seg>> {
        self.asked.push(clusters);
        Ok(self.segs.iter().map(|s| Seg { start: s.0, end: s.1, spk: s.2 }).collect())
    }
    fn print(&mut self, _: &[f32], spans: Vec<(f64, f64)>, _: &Ask) -> Result<Option<Vec<f32>>> {
        self.prints += 1;
        Ok((!spans.is_empty()).then(|| self.print.clone()))
    }
}

type W = (f64, f64, &'static str);

static NOBODY: Voices = vec![];

fn go<'a>(ear: &mut Told, words: &[W], change: impl FnOnce(&mut Ask<'a>)) -> Roles {
    heard(ear, &words.iter().map(|w| (*w, None)).collect::<Vec<_>>(), change)
}

/// То же, но источник слов известен: их распознал текст на ходу.
fn heard<'a>(ear: &mut Told, words: &[(W, Option<Src>)], change: impl FnOnce(&mut Ask<'a>)) -> Roles {
    let words: Vec<(Word, Option<Src>)> = words.iter().map(|(w, src)| (Word { start: w.0, end: w.1, text: format!(" {}", w.2) }, *src)).collect();
    let mut ask = Ask { title: "з", media: "з.m4a", models: Path::new(""), clusters: -1, threshold: 0.9, voice_sim: 0.6, threads: 1, people: &[], voices: &NOBODY,
                        split: None, hints: &[], params: json!({}) };
    change(&mut ask);
    run_with(ear, &vec![0.0; SR * 12], &words, ask, &mut Quiet, &Default::default()).unwrap()
}

/// (секунд, громкость микрофона, громкость звука компьютера): своё слышно только в микрофоне, чужое в нём – эхом.
fn tracks(parts: &[(usize, f32, f32)]) -> (Vec<f32>, Vec<f32>) {
    let (mut mic, mut sys) = (vec![], vec![]);
    for (sec, own, their) in parts {
        for i in 0..sec * SR {
            let s = if i % 2 == 0 { 1.0 } else { -1.0 };
            mic.push(s * (own + their * 0.1 + 0.0002));
            sys.push(s * (their + 0.0002));
        }
    }
    (mic, sys)
}

fn names(r: &Roles) -> Vec<&str> {
    r.data["speakers"].as_array().unwrap().iter().map(|s| s["name"].as_str().unwrap()).collect()
}

fn who(r: &Roles) -> Vec<u64> {
    r.data["turns"].as_array().unwrap().iter().flat_map(|t| t["words"].as_array().unwrap().iter().map(move |_: &Value| t["spk"].as_u64().unwrap())).collect()
}

const TWO: [W; 2] = [(0.5, 1.0, "Раз"), (1.2, 1.8, "два.")];

#[test]
fn one_marked_person_without_a_saved_voice_is_named_at_once() {
    let (mut ear, anna) = (Told::default(), ["Анна".to_string()]);
    let r = go(&mut ear, &TWO, |a| (a.clusters, a.people) = (1, &anna));
    assert!(names(&r) == ["Анна"] && r.named.is_empty() && r.text.contains("Анна: Раз два."), "{}", r.text);
    assert_eq!((ear.asked.len(), ear.prints), (0, 0)); // ни разметки, ни сверки
}

#[test]
fn a_saved_voice_decides_who_it_is_and_only_among_the_marked() {
    let saved = vec![("Анна".to_string(), vec![vec![1.0, 0.0]]), ("Борис".to_string(), vec![vec![0.9, 0.1]])];
    for (sim, people, name) in [(0.9f32, "Анна", "Анна"), (0.3, "Анна", "Спикер 1"), (0.9, "Борис", "Борис")] { // Анна похожее, но её на записи нет
        let mut ear = Told { print: vec![sim, (1.0 - sim * sim).sqrt()], ..Default::default() };
        let marked = [people.to_string(), "Вера".to_string()];
        let r = go(&mut ear, &TWO, |a| (a.clusters, a.people, a.voices) = (1, &marked, &saved));
        assert_eq!((names(&r), r.named.len()), (vec![name], (name != "Спикер 1") as usize), "{sim} {people}");
    }
}

#[test]
fn a_short_recording_without_voice_segments_is_one_speaker() {
    let r = go(&mut Told::default(), &TWO, |_| {});
    assert!(r.people == 1 && r.text.contains("Спикер 1: Раз два."), "{}", r.text);
}

#[test]
fn in_a_call_only_the_others_are_told_apart() {
    let (mic, sys) = tracks(&[(4, 0.0, 0.3), (4, 0.3, 0.0), (4, 0.0, 0.3)]);
    let words = [(0.5, 3.5, "привет"), (4.5, 7.5, "да"), (8.5, 11.5, "пока")];
    let call = |ear: &mut Told, words: &[W], clusters: i64| go(ear, words, |a| (a.clusters, a.split) = (clusters, Some((&mic[..], &sys[..], "Миша"))));
    let mut ear = Told { print: vec![1.0, 0.0], segs: vec![(0.0, 4.0, 0), (8.0, 12.0, 1)], ..Default::default() };
    let r = call(&mut ear, &words, 2); // собеседник один: размечать нечего; заговорил первым – номер его
    assert_eq!((who(&r), names(&r), ear.asked.len()), (vec![0, 1, 0], vec!["Спикер 1", "Миша"], 0));
    let r = call(&mut ear, &words, 3);
    assert_eq!((who(&r), names(&r), &ear.asked), (vec![0, 1, 2], vec!["Спикер 1", "Миша", "Спикер 2"], &vec![2])); // собеседников – без пользователя
    let r = call(&mut ear, &words, 1); // один участник: и слова из динамиков – его
    assert_eq!((who(&r), names(&r)), (vec![0, 0, 0], vec!["Миша"]));
    let r = call(&mut Told::default(), &words[..1], -1); // пользователь молчал
    assert_eq!(names(&r), ["Спикер 1"]);
    // разметка не дала отрезка на слово у стыка: ближайший отрезок – пользователя, но слово не его
    let mut ear = Told { segs: vec![(0.0, 2.0, 0)], ..Default::default() };
    let r = call(&mut ear, &[(0.5, 1.5, "раз"), (3.2, 3.9, "два"), (4.2, 5.0, "мои")], -1);
    assert_eq!(who(&r), [0, 0, 1]);
}

#[test]
fn a_known_source_is_not_guessed_again() {
    let (mic, sys) = tracks(&[(4, 0.0, 0.3), (4, 0.3, 0.0)]);
    let words = [((0.5, 3.5, "моё"), Some(Src::Mic)), ((4.5, 7.5, "их"), Some(Src::Sys))]; // по громкости вышло бы наоборот
    let r = heard(&mut Told { print: vec![1.0, 0.0], ..Default::default() }, &words, |a| (a.clusters, a.split) = (2, Some((&mic[..], &sys[..], "Миша"))));
    assert_eq!((who(&r), names(&r)), (vec![0, 1], vec!["Миша", "Спикер 1"]));
}

#[test]
fn silent_speakers_are_not_a_call() {
    let (mic, sys) = tracks(&[(12, 0.3, 0.0)]);
    let mut ear = Told { segs: vec![(0.0, 1.1, 0), (1.1, 3.0, 1)], ..Default::default() };
    let r = go(&mut ear, &TWO, |a| a.split = Some((&mic, &sys, "Миша"))); // встреча в комнате: обычная разметка
    assert_eq!((names(&r), &ear.asked), (vec!["Спикер 1", "Спикер 2"], &vec![-1]));
}

#[test]
fn names_given_live_win_over_a_similar_voice() {
    let saved = vec![("Анна".to_string(), vec![vec![1.0, 0.0]])];
    let mut ear = Told { print: vec![1.0, 0.0], segs: vec![(0.0, 1.1, 0), (1.1, 3.0, 1)], ..Default::default() };
    let hints = [(1.2, 1.8, "Анна".to_string(), true)]; // на ходу «Анной» назвали второго
    let r = go(&mut ear, &TWO, |a| (a.voices, a.hints) = (&saved, &hints));
    assert_eq!((names(&r), r.learn.len()), (vec!["Спикер 1", "Анна"], 1)); // и её голос пополнится
}
