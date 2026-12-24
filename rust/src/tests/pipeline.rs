//! Прогон одной записи: файлы результата, «Стоп» на каждом этапе и продолжение, роли, текст на ходу (test_pipeline.py).
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::pipeline::{done, resumable, stages, Job, Options, Outcome, Report, Runner, Stop};
use crate::results::{self, Res, AUTO, PARTIAL, PROSODY, SPEAKERS, SRT, TEXT};
use crate::testing::{broken, have, home, recording, Fake, Tool, SPANS};
use crate::{asr, estimate, live, models, people, places};

const FULL: &str = "[00:00:00] Раз.\n[00:00:21] Два.\n[00:00:41] Три.\n";

#[derive(Default)]
struct Log(Vec<String>);

impl Report for Log {
    fn stage(&mut self, name: &str) {
        self.0.push(name.into());
    }
    fn update(&mut self, _: f64, _: f64, what: &str) {
        self.0.push(what.into());
    }
    fn note(&mut self, text: &str) {
        self.0.push(format!("! {text}"));
    }
    fn end(&mut self, text: &str) {
        self.0.push(format!("= {text}"));
    }
    fn fail(&mut self, error: &str) {
        self.0.push(format!("ошибка: {error}"));
    }
}

struct Bench {
    fake: Arc<Fake>,
    stop: Arc<Stop>,
    job: Job,
    log: Log,
}

impl Bench {
    fn new(name: &str, speakers: bool) -> Self {
        let d = home(name);
        have(&[asr::TAG, models::ROLES]);
        let rec: PathBuf = recording(&d, "встреча/встреча.m4a");
        let job = Job { recording: rec, clusters: -1, people: vec![], restart: false, speakers, tag: asr::TAG.into(), lang: "auto".into() };
        Self { fake: Fake::new(), stop: Default::default(), job, log: Default::default() }
    }

    fn go(&mut self) -> anyhow::Result<Outcome> {
        let mut opts = Options { threads: 4, ..Default::default() };
        if let Some(m) = models::get(&self.job.tag) {
            opts.choose(m);
        }
        self.log = Log::default();
        Runner::with(opts, places::models()?, Arc::new(Tool(self.fake.clone()))).run(&self.job, &self.stop, &mut self.log)
    }

    fn run(&mut self) -> Outcome {
        self.go().unwrap()
    }

    /// Нажать «Стоп» на этом шаге и прогнать.
    fn stopped_at(&mut self, step: &'static str, what: &'static str) -> Outcome {
        self.stop = Default::default();
        let s = self.stop.clone();
        self.fake.on(step, move |w| { if w == what || what.is_empty() { s.now(); } Ok(()) });
        let o = self.run();
        self.fake.off(step);
        self.fake.took("");
        self.stop = Default::default();
        o
    }

    fn path(&self, kind: &str) -> PathBuf {
        Res::of(&self.job.recording, &self.job.tag).path(kind)
    }

    fn text(&self, kind: &str) -> String {
        results::read_text(&self.path(kind)).unwrap_or_default()
    }
}

#[test]
fn a_run_writes_named_files_and_a_ready_recording_is_skipped() {
    let mut b = Bench::new("p-run", false);
    let o = b.run();
    assert!(!o.skipped && o.stopped.is_empty() && b.text(TEXT) == FULL);
    let srt = b.text(SRT);
    assert_eq!(srt.split("\n\n").map(|p| p.split('\n').next().unwrap()).collect::<Vec<_>>(), ["1", "2", "3"]); // пустая фраза номера не занимает
    assert_eq!(b.log.0.last().unwrap(), "= Готово");
    let runs = estimate::load_runs();
    assert_eq!((runs.len(), runs[0]["audio_sec"].as_f64(), runs[0]["threads"].as_u64(), runs[0]["roles_sec"].is_null()), (1, Some(60.0), Some(4), true));
    assert!(done(&b.job) && b.run().skipped && !done(&Job { speakers: true, ..b.job.clone() }));
}

#[test]
fn stop_keeps_the_text_so_far_and_the_next_run_goes_on() {
    let mut b = Bench::new("p-stop", false);
    let o = b.stopped_at("text", "2");
    assert!(o.stopped.contains("00:00:40") && !done(&b.job) && b.log.0.last().unwrap().starts_with("= Остановлено"), "{}", o.stopped);
    let text = b.text(TEXT);
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!((lines[1], lines.len()), ("[00:00:21] Два.", 3));
    assert!(lines[2].starts_with("[остановлено на 00:00:40") && b.text(SRT).contains("остановлено на"));
    let o = b.run();
    assert!(o.resumed && b.fake.took("text") == ["2"] && b.text(TEXT) == FULL && done(&b.job) && !b.path(PARTIAL).exists());
    assert!(estimate::load_runs().is_empty()); // прерванный прогон о скорости не говорит
}

/// Программа упала или пропало питание: распознанное за последние минуты пропадает, остальное – нет.
#[test]
fn the_place_is_saved_during_the_run() {
    let mut b = Bench::new("p-save", false);
    let (p, seen) = (b.path(PARTIAL), Arc::new(Mutex::new(vec![])));
    let s = seen.clone();
    b.fake.on("text", move |_| { s.lock().unwrap().push(places::read_json(&p).unwrap().map(|v| v["next"].clone())); Ok(()) });
    let mut r = Runner::with(Options { threads: 4, ..Default::default() }, places::models().unwrap(), Arc::new(Tool(b.fake.clone())));
    r.save_every = Duration::ZERO;
    r.run(&b.job, &b.stop, &mut b.log).unwrap();
    assert_eq!(*seen.lock().unwrap(), [None, Some(json!(1)), Some(json!(2))]);
    assert!(!b.path(PARTIAL).exists());
}

#[test]
fn a_damaged_or_foreign_place_starts_over() {
    let mut b = Bench::new("p-damaged", false);
    b.stopped_at("text", "1");
    let good = places::read_json(&b.path(PARTIAL)).unwrap().unwrap();
    let with = |k: &str, v: Value| { let mut s = good.clone(); s[k] = v; s.to_string() };
    for (text, why) in [("{оборван".to_string(), "не читается"), (with("version", json!(7)), "другой версией"), (with("segments", json!([5])), "повреждён"),
                        (with("size", json!(1)), "изменился"), (with("next", json!(9)), "повреждён")] {
        results::write(&b.path(PARTIAL), &text).unwrap();
        assert!(resumable(&b.job).unwrap_err().contains(why), "{why}");
    }
    b.fake.took("");
    b.run();
    assert!(b.fake.took("text").len() == 3 && done(&b.job) && b.log.0[0].contains("распознаю сначала"));
}

#[test]
fn stop_before_there_is_any_text() {
    let mut b = Bench::new("p-early", true);
    for step in ["sound", "speech"] {
        let o = b.stopped_at(step, "");
        assert_eq!(o.stopped, "до начала распознавания", "{step}");
        assert!(!b.path(TEXT).exists() && !b.path(PARTIAL).exists());
    }
    b.run();
    assert!(b.log.0.contains(&"поиск речи 50%".to_string()) && done(&b.job));
}

#[test]
fn stop_in_roles_keeps_the_text_and_then_only_roles_are_done() {
    let mut b = Bench::new("p-roles", true);
    for step in ["roles", "pair"] { // и пока читаются отдельные дорожки
        let o = b.stopped_at(step, "");
        assert!(o.stopped.contains("текст готов") && b.text(TEXT) == FULL && !done(&b.job), "{step}: {}", o.stopped);
    }
    b.run();
    assert!(b.fake.took("text").is_empty() && done(&b.job) && !b.path(PARTIAL).exists());
    assert!(b.log.0.iter().any(|l| l.contains("остались роли")) && b.text(SPEAKERS).contains("Спикер 2: Два."));
    assert_eq!(places::read_json(&b.path(AUTO)).unwrap().unwrap()["turns"].as_array().unwrap().len(), 3);
}

#[test]
fn a_stopped_rerun_leaves_the_previous_result() {
    let mut b = Bench::new("p-rerun", true);
    b.run();
    let before = (b.text(TEXT), b.text(SPEAKERS), b.text(AUTO));
    results::write(&b.path(PROSODY), "таблица прежней версии\n").unwrap();
    b.job.restart = true;
    let o = b.stopped_at("text", "2");
    assert!(o.stopped.contains("не тронут"), "{}", o.stopped);
    b.stopped_at("roles", ""); // текст готов, но без ролей это половина результата
    assert_eq!((b.text(TEXT), b.text(SPEAKERS), b.text(AUTO)), before);
    assert!(b.path(PROSODY).exists());
    b.run();
    assert!(done(&b.job) && !b.path(PROSODY).exists()); // таблица относилась к прежним ролям
}

#[test]
fn no_speech_counts_as_done() {
    let mut b = Bench::new("p-silence", true);
    *b.fake.sec.lock().unwrap() = 5.0;
    b.run();
    assert!(done(&b.job) && b.text(SPEAKERS).contains("Речи не найдено") && b.fake.took("roles").is_empty());
}

/// Раньше обе дорожки созвона лежали в памяти всё распознавание – по сотням мегабайт на час встречи.
#[test]
fn separate_tracks_are_read_only_for_roles() {
    let mut b = Bench::new("p-pair", true);
    b.fake.pair.store(true, Ordering::Relaxed);
    let order = Arc::new(Mutex::new(vec![]));
    for step in ["text", "pair", "roles"] {
        let o = order.clone();
        b.fake.on(step, move |_| { o.lock().unwrap().push(step); Ok(()) });
    }
    b.run();
    assert_eq!(*order.lock().unwrap(), ["text", "text", "text", "pair", "roles"]);
    assert!(b.fake.took("roles")[0].ends_with("я «Я»")); // не назвался
    places::save_settings(json!({"me": "Миша"})).unwrap();
    b.job.restart = true;
    b.run();
    assert!(b.fake.took("roles")[0].ends_with("я «Миша»"));
    b.job.speakers = false;
    b.run();
    assert!(b.fake.took("pair").is_empty()); // без ролей дорожки не нужны
}

#[test]
fn people_reach_roles_and_their_voices_are_learned() {
    let mut b = Bench::new("p-people", true);
    (b.job.people, b.job.clusters) = (vec!["Анна".into()], 1);
    b.run();
    assert_eq!(b.fake.took("roles"), ["участников 1, люди [Анна], подсказки [], я «»"]);
    assert_eq!(people::load(&places::voices()), [("Анна".to_string(), vec![vec![1.0, 0.0]])]);
    assert!(b.log.0.iter().any(|l| l == "! Голос Анна: новый голос"));
    assert_eq!(stages(&b.job), ["Подготовка аудио", "Распознавание"]); // один человек – делить некого
    assert_eq!((stages(&Job { clusters: 3, ..b.job.clone() }).len(), stages(&Job { clusters: -1, ..b.job.clone() }).len()), (3, 4));
}

/// Черновик текста на ходу: (источник, с, по, текст, номер участника).
fn draft(b: &Bench, covered: Value, phrases: &[(&str, f64, f64, &str, u64)], voices: Value) {
    let phrases: Vec<Value> = phrases.iter().map(|(src, a, e, t, v)| json!({"src": src, "start": a, "end": e, "text": t, "voice": v, "words": [{"w": format!(" {t}"), "s": a, "e": e}]})).collect();
    let (size, mtime) = live::fingerprint(&b.job.recording).unwrap();
    let d = json!({"version": 1, "model": asr::TAG, "media": {"size": size, "mtime": mtime}, "covered": covered, "phrases": phrases, "voices": voices});
    results::write(&results::recording_file(&b.job.recording, results::LIVE_DATA), &d.to_string()).unwrap();
}

#[test]
fn what_was_heard_live_is_not_recognized_again() {
    let mut b = Bench::new("p-live", true);
    // прослушано 0–40 с обоими источниками: распознаётся только последний кусок
    draft(&b, json!([["mic", 0.0, 39.8], ["sys", 0.0, 40.2]]), &[("sys", 0.2, 4.0, "Привет.", 0), ("mic", 25.0, 29.0, "Да.", 0), ("sys", 5.2, 5.6, "Ага.", 0)], json!({}));
    let o = b.run();
    assert_eq!((o.from_live, b.fake.took("text"), b.text(TEXT)), (2, vec!["2".to_string()], "[00:00:00] Привет.\n[00:00:05] Ага.\n[00:00:25] Да.\n[00:00:41] Три.\n".into()));
    assert!(estimate::load_runs().is_empty()); // быстрый текст не портит оценку скорости
    // другой модели и «Заново» черновик не подходит: просили другой текст
    for (tag, restart) in [("whisper-medium", false), (asr::TAG, true)] {
        (b.job.tag, b.job.restart) = (tag.into(), restart);
        b.run();
        assert_eq!(b.fake.took("text").len(), 3, "{tag}");
    }
}

#[test]
fn a_recording_heard_whole_needs_no_recognition() {
    let mut b = Bench::new("p-live-whole", false);
    draft(&b, json!([["mic", 0.0, 59.8]]), &[("mic", 0.2, 4.0, "Привет.", 0), ("mic", 30.0, 31.0, "Пока.", 0)], json!({}));
    b.run();
    assert_eq!(b.text(TEXT), "[00:00:00] Привет.\n[00:00:30] Пока.\n");
    let log = b.fake.took("speech");
    assert!(log.is_empty());
}

#[test]
fn names_given_live_reach_roles_as_hints() {
    let mut b = Bench::new("p-hints", true);
    draft(&b, json!([["mic", 0.0, 60.0]]), &[("mic", 0.2, 4.0, "Привет.", 1), ("mic", 6.0, 9.0, "Да.", 2)],
          json!({"1": {"name": "Анна", "user": true, "me": false}, "2": {"name": "", "user": false, "me": false}}));
    b.run();
    assert!(b.fake.took("roles")[0].contains("подсказки [Анна]"));
    b.job.restart = true; // «Заново» – без подсказок с хода
    b.run();
    assert!(b.fake.took("roles")[0].contains("подсказки []"));
}

#[test]
fn the_language_found_before_the_stop_is_kept() {
    let mut b = Bench::new("p-lang", false);
    b.job.tag = "whisper-medium".into();
    b.stopped_at("text", "1");
    b.run();
    assert_eq!(b.fake.took("start"), ["auto ru"]);
}

#[test]
fn an_error_says_where_it_happened_and_does_not_hide_the_cause() {
    let mut b = Bench::new("p-error", true);
    b.fake.on("text", |_| broken("память кончилась"));
    assert_eq!(b.go().unwrap_err().to_string(), "память кончилась"); // на первом куске сохранять ещё нечего
    assert!(!b.path(PARTIAL).exists() && b.log.0.last().unwrap() == "ошибка: память кончилась");
    b.fake.on("text", |i| if i == "1" { broken("память кончилась") } else { Ok(()) });
    let e = b.go().unwrap_err().to_string();
    assert!(e.starts_with("память кончилась") && e.contains("00:00:20"), "{e}");
    assert_eq!(resumable(&b.job).unwrap().next, 1);
}

/// Оценка времени берёт скорость распознавания: подготовка звука в неё не входит.
#[test]
fn the_time_of_text_excludes_preparing_the_sound() {
    let mut b = Bench::new("p-time", false);
    b.fake.on("sound", |_| { std::thread::sleep(Duration::from_millis(400)); Ok(()) });
    let t = Instant::now();
    let text = b.run().text_sec;
    assert!(text + 0.4 <= t.elapsed().as_secs_f64(), "{text}");
}

#[test]
fn pause_and_stop_from_another_thread() {
    let stop = Arc::new(Stop::default());
    let later = |f: fn(&Stop)| { let s = stop.clone(); places::spawn(move || { std::thread::sleep(Duration::from_millis(50)); f(&s) }) };
    stop.pause(true);
    later(|s| s.pause(false));
    assert!(!stop.wait());
    stop.pause(true);
    later(Stop::now);
    assert!(stop.wait()); // «Стоп» снимает и паузу
    stop.pause(true);
    let t = Instant::now();
    assert!(stop.wait() && t.elapsed() < Duration::from_secs(1)); // пауза после «Стоп» не вешает
    assert_eq!(SPANS.len(), 3);
}
