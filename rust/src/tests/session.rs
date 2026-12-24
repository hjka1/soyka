//! Текст на ходу без моделей: речь – где звук громче 0,1, «распознанный» текст и голос – по громкости фразы (test_live.py).
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{json, Value};

use crate::results::{self, LIVE_DATA, LIVE_TEXT};
use crate::session::{self, Detector, Draft, Engine, Live, Setup};
use crate::testing::{broken, folder, wait_for, Events};
use crate::voices::Voices;
use crate::{live, Segment, Src, Word};

/// Фраза кончается на первом тихом окне.
#[derive(Default)]
struct Loud {
    at: usize,
    from: Option<usize>,
    done: Vec<(usize, usize)>,
}

impl Detector for Loud {
    fn hear(&mut self, window: &[f32]) {
        let loud = peak(window) > 0.1;
        if loud && self.from.is_none() {
            self.from = Some(self.at);
        } else if !loud {
            self.end();
        }
        self.at += window.len();
    }
    fn speaking(&self) -> bool {
        self.from.is_some()
    }
    fn phrase(&mut self) -> Option<(usize, usize)> {
        (!self.done.is_empty()).then(|| self.done.remove(0))
    }
    fn end(&mut self) {
        self.done.extend(self.from.take().map(|a| (a, self.at)));
    }
}

fn peak(x: &[f32]) -> f32 {
    x.iter().fold(0.0, |m, v| v.abs().max(m))
}

/// Громкость фразы в десятых -> что сказано и чьим голосом.
fn said(x: &[f32]) -> (&'static str, Vec<f32>) {
    match peak(x) { // фильтр чуть поднимает пики
        p if p > 0.8 => ("ну давайте", vec![0.0, 0.0, 1.0]),
        p if p > 0.6 => ("Да, согласен", vec![0.0, 1.0, 0.0]),
        p if p > 0.4 => ("раз два три", vec![1.0, 0.0, 0.0]),
        _ => ("", vec![0.0; 3]),
    }
}

fn engine(recognize: impl FnMut(&[f32]) -> anyhow::Result<Vec<Segment>> + Send + 'static) -> Arc<Mutex<Engine>> {
    Arc::new(Mutex::new(Engine { recognize: Box::new(recognize), voice: Some(Box::new(|x| Ok(said(x).1))), detector: Box::new(|| Ok(Box::<Loud>::default())) }))
}

/// Слова – по 0,1 с от начала куска.
fn hear(x: &[f32]) -> anyhow::Result<Vec<Segment>> {
    let text = said(x).0;
    let words: Vec<Word> = text.split_whitespace().enumerate().map(|(i, w)| Word { start: i as f64 * 0.1, end: i as f64 * 0.1 + 0.1, text: format!(" {w}") }).collect();
    Ok(if text.is_empty() { vec![] } else { vec![Segment { start: 0.0, end: 1.0, text: text.into(), words, src: None }] })
}

/// Звук 48 кГц, 3 секунды: фраза громкостью level с 0,3 до 2,4 с.
fn block(level: f32) -> Vec<f32> {
    (0..3 * 48000).map(|i| if (14_400..115_200).contains(&i) { level } else { 0.0 }).collect()
}

struct Take {
    rec: PathBuf,
    events: Events,
}

impl Take {
    fn new(name: &str) -> Self {
        Self { rec: folder(name).join("з").join("з.m4a"), events: Events::default() }
    }

    fn setup(&self, call: bool, voices: Option<Arc<Voices>>) -> Setup {
        Setup { emit: self.events.emit(), recording: self.rec.clone(), me: "Миша".into(), call, prior: Draft::default(), voices }
    }

    /// (источник, громкость, с какой секунды) – как их отдал бы диктофон.
    fn run(&self, call: bool, voices: Option<Arc<Voices>>, sound: &[(Src, f32, usize)]) -> Draft {
        let l = Live::start(engine(hear), self.setup(call, voices));
        for (src, level, at) in sound {
            block(*level).chunks(4800).enumerate().for_each(|(i, b)| l.feed.put(*src, b, at * 48000 + i * 4800));
            wait_for("звук прослушан", || l.feed.waiting() == 0);
        }
        l.close()
    }

    /// Черновик – как его потом возьмёт очередь.
    fn load(&self) -> Option<live::Draft> {
        results::write(&self.rec, "звук").unwrap();
        session::stamp(&self.rec);
        live::load(&self.rec)
    }

    fn text(&self) -> String {
        results::read_text(&results::recording_file(&self.rec, LIVE_TEXT)).unwrap()
    }

    fn of(&self, kind: &str) -> Vec<Value> {
        self.events.all().into_iter().filter(|e| e["kind"] == kind).collect()
    }
}

fn texts(d: &Draft) -> Vec<(Src, &str)> {
    let mut p: Vec<_> = d.phrases.iter().collect();
    p.sort_by(|a, b| a.start.total_cmp(&b.start));
    p.into_iter().map(|p| (p.src, p.text.as_str())).collect()
}

#[test]
fn echo_of_the_speakers_is_dropped_and_own_words_are_kept() {
    let t = Take::new("s-echo");
    let d = t.run(true, None, &[(Src::Sys, 0.5, 0), (Src::Mic, 0.5, 0), // микрофон слышит динамики
                                (Src::Mic, 0.7, 3), (Src::Sys, 0.0, 3), (Src::Sys, 0.5, 6), (Src::Mic, 0.0, 6)]);
    assert_eq!(texts(&d), [(Src::Sys, "раз два три"), (Src::Mic, "Да, согласен"), (Src::Sys, "раз два три")]);
    assert_eq!(t.text(), "[00:00:00] Собеседники: раз два три\n[00:00:03] Миша: Да, согласен\n[00:00:06] Собеседники: раз два три\n");
    let d = t.load().unwrap(); // слова – со временем от начала записи
    let mine = &d.phrases[1];
    assert_eq!(mine.words.iter().map(|w| w.text.as_str()).collect::<Vec<_>>(), [" Да,", " согласен"]);
    assert!((mine.words[0].start - (3.3 - 0.2)).abs() < 0.05, "{}", mine.words[0].start); // кусок распознаётся с полем
    assert!(d.heard(0.0, 9.0) && !d.heard(0.0, 12.0) && d.covered.len() == 2);
}

#[test]
fn a_draft_while_speaking_and_the_final_on_a_pause() {
    let t = Take::new("s-partial");
    let l = Live::start(engine(hear), t.setup(false, None));
    l.feed.put(Src::Mic, &[0.7; 48000], 0); // говорит и не замолчал
    wait_for("черновик фразы", || !t.events.all().is_empty());
    assert_eq!(t.of("partial")[0]["text"], "Да, согласен");
    l.feed.put(Src::Mic, &[0.0; 9600], 48000);
    l.close();
    let kinds: Vec<_> = t.events.all().iter().map(|e| (e["kind"].clone(), e["text"].clone(), e["who"].clone())).collect();
    assert_eq!(kinds[kinds.len() - 2..], [(json!("partial"), json!(""), json!("")), (json!("final"), json!("Да, согласен"), json!(""))]);
    assert_eq!(t.text(), "[00:00:00] Да, согласен\n"); // один источник – без подписи
}

#[test]
fn everyone_in_the_room_is_told_apart_by_voice() {
    let t = Take::new("s-room");
    let voices = Arc::new(Voices::new(vec![("Анна".into(), vec![vec![0.0, 0.0, 1.0]])], "Миша", 0.6));
    let d = t.run(false, Some(voices), &[(Src::Mic, 0.5, 0), (Src::Mic, 0.7, 3), (Src::Mic, 0.9, 6), (Src::Mic, 0.5, 9)]);
    assert_eq!(t.of("final").iter().map(|e| e["who"].as_str().unwrap().to_string()).collect::<Vec<_>>(), ["Спикер 1", "Спикер 2", "Анна", "Спикер 1"]);
    assert!(!t.of("voices").is_empty() && d.whole(12.0) && !d.whole(20.0));
    assert_eq!(t.load().unwrap().hints.iter().map(|h| h.2.as_str()).collect::<Vec<_>>(), ["Анна"]);
}

#[test]
fn in_a_call_the_microphone_is_the_user() {
    let t = Take::new("s-call");
    let voices = Arc::new(Voices::new(vec![("Анна".into(), vec![vec![0.0, 0.0, 1.0]])], "Миша", 0.6));
    t.run(true, Some(voices), &[(Src::Sys, 0.5, 0), (Src::Mic, 0.0, 0), (Src::Mic, 0.7, 3), (Src::Sys, 0.0, 3), (Src::Sys, 0.9, 6), (Src::Mic, 0.0, 6)]);
    let mut got: Vec<_> = t.of("final").iter().map(|e| (e["start"].as_f64().unwrap() as u32, e["src"].clone(), e["who"].clone(), e["voice"].clone())).collect();
    got.sort_by_key(|g| g.0);
    assert_eq!(got, [(0, json!("sys"), json!("Спикер 1"), json!(1)), (3, json!("mic"), json!("Миша"), json!(0)), (6, json!("sys"), json!("Анна"), json!(2))]);
    assert_eq!(t.load().unwrap().hints.iter().map(|h| h.2.as_str()).collect::<Vec<_>>(), ["Анна"]); // пользователя знает микрофон
}

#[test]
fn the_second_session_keeps_the_first_one() {
    let t = Take::new("s-second");
    let first = t.run(false, None, &[(Src::Mic, 0.7, 0)]);
    let l = Live::start(engine(hear), Setup { prior: first, ..t.setup(false, None) });
    l.feed.put(Src::Mic, &block(0.5), 10 * 48000); // включили снова через 7 секунд
    let d = l.close();
    assert_eq!(texts(&d), [(Src::Mic, "Да, согласен"), (Src::Mic, "раз два три")]);
    let d = t.load().unwrap();
    assert!(d.heard(0.0, 2.9) && d.heard(10.0, 12.9) && !d.heard(0.0, 12.9));
}

/// Ноутбук уснул посреди фразы, а под конец отключили наушники: тишину не слушают, но слышанным всё это считается.
/// Раньше: после пропавшего микрофона остаток встречи распознавался второй раз.
#[test]
fn long_silence_is_heard_without_listening_to_it() {
    let t = Take::new("s-gap");
    let l = Live::start(engine(hear), t.setup(false, None));
    let hour = 3600 * 48000;
    l.feed.put(Src::Mic, &[], 0); // микрофон открылся не сразу
    l.feed.put(Src::Mic, &block(0.7)[..96_000], 10 * 48000); // не договорил
    l.feed.put(Src::Mic, &[], 12 * 48000);
    l.feed.put(Src::Mic, &[], hour);
    l.feed.put(Src::Mic, &block(0.5), hour);
    l.feed.put(Src::Mic, &[], hour + 3 * 48000);
    l.feed.put(Src::Mic, &[], 2 * hour);
    let d = l.close();
    assert_eq!(texts(&d), [(Src::Mic, "Да, согласен"), (Src::Mic, "раз два три")]);
    assert!((d.phrases[0].start - 10.3).abs() < 0.1 && (d.phrases[1].start - 3600.3).abs() < 0.1, "{:?}", d.phrases);
    assert_eq!(d.covered, [(Src::Mic, 0.0, 7200.0)]);
}

/// Упало на второй фразе: прослушанным считается только до неё – остальное распознает очередь.
#[test]
fn a_failure_inside_a_phrase_does_not_mark_it_heard() {
    let t = Take::new("s-failure");
    let l = Live::start(engine(|x| if said(x).0 == "ну давайте" { broken("модель упала").map(|_| vec![]) } else { hear(x) }), t.setup(false, None));
    l.feed.put(Src::Mic, &block(0.7), 0);
    l.feed.put(Src::Mic, &block(0.9), 3 * 48000);
    wait_for("ошибка", || !t.of("error").is_empty());
    assert!(t.of("error")[0]["text"].as_str().unwrap().contains("модель упала"));
    let waiting = l.feed.waiting();
    l.feed.put(Src::Mic, &[0.0; 4800], 6 * 48000);
    assert_eq!(l.feed.waiting(), waiting); // звук дальше не копится
    let d = l.close();
    assert!(texts(&d) == [(Src::Mic, "Да, согласен")] && d.covered.len() == 1 && (2.0..=3.1).contains(&d.covered[0].2), "{:?}", d.covered);
}

#[test]
fn a_session_that_cannot_keep_up_is_switched_off_once() {
    let t = Take::new("s-lagging");
    let calls = Arc::new(AtomicUsize::new(0));
    let c = calls.clone();
    let l = Live::start(engine(move |_| { c.fetch_add(1, Ordering::Relaxed); std::thread::sleep(Duration::from_millis(200)); Ok(vec![]) }), t.setup(false, None));
    (0..700).for_each(|i| l.feed.put(Src::Mic, if i % 2 == 0 { &[0.7; 1600] } else { &[0.0; 1600] }, i * 1600));
    assert!(t.of("error").len() == 1 && t.of("error")[0]["text"].as_str().unwrap().contains("не успевает") && l.feed.waiting() <= 602);
    drop(l); // остаток дослушивать незачем
}

#[test]
fn a_draft_belongs_to_its_recording() {
    let t = Take::new("s-stamp");
    assert!(live::load(&t.rec).is_none());
    t.run(false, None, &[(Src::Mic, 0.7, 0)]);
    results::write(&t.rec, "звук").unwrap();
    assert!(live::load(&t.rec).is_none()); // без отметки о файле не берётся
    assert_eq!(t.load().unwrap().phrases[0].text, "Да, согласен");
    let file = results::recording_file(&t.rec, LIVE_DATA);
    let good = std::fs::read_to_string(&file).unwrap();
    for bad in ["{оборван".to_string(), good.replace("gigaam-v4-rnnt", "whisper"), good.replace("\"version\": 1", "\"version\": 9")] {
        std::fs::write(&file, bad).unwrap();
        assert!(live::load(&t.rec).is_none());
    }
    std::fs::write(&file, good).unwrap();
    assert!(live::load(&t.rec).is_some());
    results::write(&t.rec, "другая запись").unwrap(); // запись заменили
    assert!(live::load(&t.rec).is_none());
}
