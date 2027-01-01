//! Очередь окна и поток распознавания: порядок, пауза, «Стоп», ошибки, переименование, испорченные файлы.
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use crate::pipeline::text_complete;
use crate::queue::{Item, Queue, Worker};
use crate::results::{self, Res, AUTO, PARTIAL, REVIEW, SPEAKERS, TEXT};
use crate::testing::{broken, home, recording, wait_for, Desk, Fake, Tool};
use crate::{asr, estimate, models, places};

const FULL: &str = "[00:00:00] Раз.\n[00:00:21] Два.\n[00:00:41] Три.\n";

fn types(d: &Desk) -> Vec<String> {
    d.events.of(&["loading", "loaded", "start", "done", "stopped", "error", "fatal", "idle"]).iter().map(|e| e["type"].as_str().unwrap().into()).collect()
}

/// Очередь без спикеров: только текст.
fn plain(name: &str, files: &[&str]) -> Desk {
    let d = Desk::new(name, files);
    d.queue.set_options(&json!({"speakers": false}));
    d
}

fn names(q: &Queue) -> Vec<String> {
    q.lock().items.iter().map(|i| results::name(&i.path)).collect()
}

// ---------------------------------------------------------------- список

#[test]
fn folders_are_unfolded_and_the_same_recording_is_not_added_twice() {
    let d = Desk::new("q-add", &[]);
    let recs = d.dir.join("rec");
    for n in ["a.m4a", "b.mp4", "c.wav", "notes.txt", "d.mic.part.wav"] {
        recording(&recs, n);
    }
    let added = d.queue.add(&[recs.clone()], false, None);
    assert_eq!(names(&d.queue), ["a.m4a", "b.mp4", "c.wav"]); // дорожка идущей записи (.part.wav) – не запись
    assert!(added.unsupported.is_empty()); // чужое внутри папки – не в счёт
    assert!(recs.join("a.m4a").exists() && added.items[0].path == recs.join("a").join("a.m4a")); // копия в своей папке, сама осталась
    let again = d.queue.add(&[recs.join("a.m4a"), recs.join("a").join("a.m4a"), recs.join("notes.txt"), recs.join("нет.m4a")], false, None);
    assert_eq!((again.items.len(), again.duplicates, again.unsupported, again.missing),
               (0, vec!["a.m4a".to_string(); 2], vec!["notes.txt".to_string()], vec!["нет.m4a".to_string()]));
    assert_eq!(d.queue.add(&[recs], false, None).duplicates.len(), 6); // и записи, и их копии – уже в очереди

    d.queue.move_to(&d.id(2), 0);
    assert_eq!((d.queue.set_clusters(&d.id(0), 2), d.queue.add_person(&d.id(0), "Анна")), (String::new(), String::new()));
    d.queue.set_options(&json!({"speakers": false, "threads": 4}));
    let q = Queue::with(Arc::new(Tool(Fake::new()))); // окно закрыли и открыли
    assert_eq!(names(&q), ["c.wav", "a.m4a", "b.mp4"]);
    let first = q.lock().items[0].clone();
    assert_eq!((first.clusters, first.people, first.duration), (2, vec!["Анна".to_string()], Some(60.0)));
    assert_eq!((q.opts().speakers, q.opts().threads), (false, 4));
}

#[test]
fn a_recording_dropped_twice_at_once_is_added_once() {
    let d = Desk::new("q-twice", &[]);
    let p = recording(&d.dir, "a.m4a");
    let all: Vec<_> = (0..8).map(|_| { let (q, p) = (d.queue.clone(), p.clone()); places::spawn(move || q.add(&[p], false, None).items.len()) }).collect();
    assert_eq!(all.into_iter().map(|t| t.join().unwrap()).sum::<usize>(), 1);
    assert_eq!(names(&d.queue), ["a.m4a"]);
}

#[test]
fn people_never_exceed_participants() {
    let d = Desk::new("q-people", &["a.m4a"]);
    let (q, id) = (&d.queue, d.id(0));
    assert!(q.set_clusters(&id, 1).is_empty() && q.add_person(&id, "Анна").is_empty());
    assert!(q.add_person(&id, "Борис").contains("увеличьте") && q.add_person(&id, "Анна").contains("уже"));
    assert!(q.set_clusters(&id, -1).is_empty() && q.add_person(&id, "Борис").is_empty()); // «определить» – сколько угодно
    assert!(q.set_clusters(&id, 1).contains("убрать лишних") && q.set_clusters(&id, 0).contains("не меньше"));
    assert!(q.set_clusters("нет", 1).contains("больше нет") && q.add_person("нет", "Анна").contains("больше нет"));
    q.rename_person("Анна", None); // голос удалили
    assert_eq!(d.item(0).people, ["Борис"]);
}

/// Раньше имя менялось только у отмеченных, и в готовой записи прежнее имя висело как «не найден».
#[test]
fn a_renamed_person_is_renamed_among_the_expected_too() {
    let d = Desk::new("q-expected", &["a.m4a"]);
    d.queue.edit(&d.id(0), |i| (i.people, i.expected) = (vec!["Анна".into()], vec!["Анна".into(), "Борис".into()]));
    d.queue.rename_person("Анна", Some("Аня"));
    assert_eq!((d.item(0).people, d.item(0).expected), (vec!["Аня".to_string()], vec!["Аня".to_string(), "Борис".into()]));
}

#[test]
fn strange_values_in_the_queue_file_become_defaults() {
    let d = home("q-strange");
    let (a, b) = (recording(&d, "a/a.m4a"), recording(&d, "b/b.mp4"));
    let file = json!({"version": 1, "options": {"device": "луна", "asr": "нет", "lang": 5}, "items": [
        {"path": a, "people": null, "clusters": "2", "restart": 1, "speakers": "да"}, {"path": 5}, {"path": b, "speakers": false}]});
    results::write(&places::queue(), &file.to_string()).unwrap();
    let q = Queue::with(Arc::new(Tool(Fake::new())));
    let items = q.lock().items.clone();
    assert_eq!((items.len(), items[0].people.len(), items[0].clusters, items[0].restart), (2, 0, -1, false));
    assert_eq!((items[0].speakers, items[1].speakers), (None, Some(false)));
    assert_eq!((q.opts(), q.trouble()), (Default::default(), ""));
}

/// Раньше нечитаемая очередь молча становилась пустой, и первое же изменение записывало пустую поверх.
#[test]
fn an_unreadable_queue_is_kept_aside_and_told_about() {
    let d = home("q-broken");
    let copies = || std::fs::read_dir(d.join("данные")).unwrap().flatten().filter(|e| e.file_name().to_string_lossy().contains("испорчен")).map(|e| e.path()).collect::<Vec<_>>();
    results::write(&places::queue(), "{\"version\": 1, \"items\": [{\"path\"").unwrap();
    let q = Queue::with(Arc::new(Tool(Fake::new())));
    q.set_options(&json!({"speakers": false}));
    assert!(q.trouble().contains("начата заново"), "{}", q.trouble());
    assert_eq!(copies().len(), 1);
    assert!(std::fs::read_to_string(&copies()[0]).unwrap().starts_with("{\"version\": 1, \"items\": [{\"path\""));
    // очередь от более новой версии программы – тоже не поверх
    std::fs::remove_file(&copies()[0]).unwrap();
    results::write(&places::queue(), "{\"version\": 2, \"items\": []}").unwrap();
    assert!(!Queue::with(Arc::new(Tool(Fake::new()))).trouble().is_empty() && copies().len() == 1);
    // метка BOM, которую дописывает Блокнот, – не порча
    let rec = recording(&d, "a/a.m4a");
    std::fs::write(places::queue(), format!("\u{feff}{}", json!({"version": 1, "items": [{"path": rec}]}))).unwrap();
    let q = Queue::with(Arc::new(Tool(Fake::new())));
    assert!(q.trouble().is_empty() && names(&q) == ["a.m4a"]);
}

// ---------------------------------------------------------------- прогон

#[test]
fn recordings_run_in_order_and_ready_ones_are_skipped() {
    let d = plain("q-order", &["a.m4a", "b.mp4", "c.wav"]);
    d.run();
    assert_eq!([0, 1, 2].map(|i| d.state(i)), ["done"; 3]);
    let done: Vec<String> = d.events.of(&["done"]).iter().map(|e| e["id"].as_str().unwrap().into()).collect();
    assert_eq!(done, [d.id(0), d.id(1), d.id(2)]);
    assert_eq!(types(&d).last().unwrap(), "idle");
    assert_eq!((d.text(0, TEXT), d.row(0)["result"].clone(), d.row(0)["reviews"].clone()), (FULL.into(), json!(asr::TAG), json!([]))); // без спикеров править нечего
    results::write(&d.res(0).path(AUTO), "{}").unwrap();
    assert_eq!(d.row(0)["reviews"], json!([asr::TAG]));
    d.events.clear();
    d.run();
    assert_eq!(types(&d), ["idle"]); // делать нечего
    assert_eq!(d.fake.took("load"), ["gigaam-v4-rnnt-cpp cpu"]); // модель – один раз на очередь
}

#[test]
fn stop_keeps_the_place_and_the_next_start_goes_on() {
    let d = plain("q-stop", &["a.m4a", "b.mp4"]);
    let w = d.worker.clone();
    d.fake.on("text", move |i| { if i == "1" { w.stop_now(); } Ok(()) });
    d.run();
    let row = d.row(0);
    assert_eq!((d.state(0), row["pos"].as_f64(), row["total"].as_f64(), d.state(1)), ("paused".into(), Some(20.3), Some(60.0), "queued".into()));
    assert_eq!((row["wave"].as_str().unwrap().len(), d.events.of(&["wave"]).len()), (400, 1)); // волна – и после перезапуска окна
    assert_eq!(Queue::with(Arc::new(Tool(Fake::new()))).lock().items[0].wave.len(), 400);
    assert!(!text_complete(&d.res(0).path(TEXT)));
    d.fake.off("text");
    d.fake.took("");
    d.run();
    assert_eq!((d.state(0), d.state(1), d.text(0, TEXT)), ("done".into(), "done".into(), FULL.into()));
    assert_eq!(d.row(0)["wave"], ""); // готовой она не нужна
    assert_eq!(d.fake.took("text"), ["1", "2", "0", "1", "2"]); // первая – с места остановки
}

#[test]
fn stop_after_the_current_one_finishes_it() {
    let d = plain("q-after", &["a.m4a", "b.mp4"]);
    let w = d.worker.clone();
    d.fake.on("text", move |_| {
        w.set_stop_after(true);
        let s = w.snapshot();
        assert!(s["stop_after"] == true && s["stopping"] == false); // это разные кнопки
        Ok(())
    });
    d.run();
    assert_eq!((d.state(0), d.state(1)), ("done".into(), "queued".into()));
}

#[test]
fn pause_holds_until_resumed() {
    let d = plain("q-pause", &["a.m4a"]);
    let w = d.worker.clone();
    d.fake.on("text", move |i| { if i == "0" { w.pause(); } Ok(()) });
    d.worker.start();
    wait_for("пауза", || d.worker.snapshot()["paused"] == true);
    std::thread::sleep(Duration::from_millis(150));
    assert!(d.worker.busy() && d.row(0)["state"] == "running" && d.row(0)["paused"] == true);
    assert!(d.fake.took("text").len() <= 1); // на паузе работа стоит
    d.worker.resume();
    d.idle();
    assert_eq!(d.state(0), "done");
    assert_eq!(d.events.of(&["paused", "resumed"]).iter().map(|e| e["type"].clone()).collect::<Vec<_>>(), ["paused", "resumed"]);
}

#[test]
fn pause_during_the_last_piece_holds_the_next_recording() {
    let d = plain("q-between", &["a.m4a", "b.mp4"]);
    let (w, b) = (d.worker.clone(), d.id(1));
    let second = Arc::new(AtomicBool::new(false));
    let s = second.clone();
    d.fake.on("text", move |i| {
        if w.running().as_deref() == Some(&b) { s.store(true, Ordering::Relaxed); } else if i == "2" { w.pause(); }
        Ok(())
    });
    d.worker.start();
    wait_for("первая готова", || d.state(0) == "done");
    std::thread::sleep(Duration::from_millis(150));
    assert!(d.worker.busy() && !second.load(Ordering::Relaxed));
    d.worker.resume();
    d.idle();
    assert_eq!(d.state(1), "done");
}

#[test]
fn the_dictaphone_holds_the_queue_apart_from_the_users_pause() {
    let d = plain("q-hold", &["a.m4a"]);
    d.worker.hold(true); // текст на ходу шёл ещё до «Начать»
    d.worker.start();
    std::thread::sleep(Duration::from_millis(150));
    let s = d.worker.snapshot();
    assert!(s["busy"] == true && s["paused"] == true && s["user_paused"] == false && d.fake.took("text").is_empty());
    d.worker.resume(); // «Продолжить» её не снимает
    std::thread::sleep(Duration::from_millis(100));
    assert!(d.worker.snapshot()["paused"] == true);
    d.worker.pause();
    d.worker.hold(false); // а пауза пользователя остаётся и без диктофона
    std::thread::sleep(Duration::from_millis(100));
    assert!(d.worker.snapshot()["user_paused"] == true && d.fake.took("text").is_empty());
    d.worker.resume();
    d.idle();
    assert_eq!(d.state(0), "done");
}

#[test]
fn a_new_name_waits_for_the_end_of_recognition() {
    let d = plain("q-rename", &["a.m4a"]);
    let (w, id) = (d.worker.clone(), d.id(0));
    d.fake.on("text", move |i| {
        if i == "0" {
            assert!(w.rename(&id, "а:б").is_err()); // негодное имя – сразу
            assert_eq!(w.rename(&id, "Планёрка").unwrap(), json!({"pending": "Планёрка"}));
        }
        Ok(())
    });
    d.run();
    let new = d.dir.join("Планёрка").join("Планёрка.m4a");
    assert_eq!((d.item(0).path, d.state(0)), (new, "done".into()));
    assert!(d.dir.join("Планёрка").join(asr::TAG).join("Планёрка – text.txt").exists() && !d.dir.join("a").exists());
    assert_eq!(d.events.of(&["renamed"]).len(), 1);
    let now = d.worker.rename(&d.id(0), "Итог").unwrap(); // очередь стоит – сразу
    assert_eq!(now, json!({"path": d.dir.join("Итог").join("Итог.m4a").to_string_lossy()}));
    assert!(d.worker.rename("нет", "Имя").unwrap_err().text.contains("больше нет"));
}

#[test]
fn a_cancelled_new_name_is_not_applied() {
    let d = plain("q-rename-off", &["a.m4a"]);
    let (w, id) = (d.worker.clone(), d.id(0));
    d.fake.on("text", move |i| {
        match i { "0" => { w.rename(&id, "Планёрка").unwrap(); } "1" => w.cancel_rename(&id), _ => {} }
        Ok(())
    });
    d.run();
    assert_eq!((results::name(&d.item(0).path), d.item(0).pending_name), ("a.m4a".into(), String::new()));
}

#[test]
fn a_failed_recording_is_marked_and_the_queue_goes_on() {
    let d = plain("q-failed", &["a.m4a", "b.mp4"]);
    d.fake.on("sound", |name| if name == "a" { broken("ffmpeg не смог прочитать файл") } else { Ok(()) });
    d.run();
    assert_eq!((d.state(0), d.state(1)), ("error".into(), "done".into()));
    assert!(d.row(0)["error"].as_str().unwrap().contains("ffmpeg") && d.row(0).get("eta").is_none());
    d.fake.off("sound");
    d.run();
    assert_eq!(d.state(0), "error"); // сама не повторяется
    d.worker.retry(&d.id(0));
    d.run();
    assert_eq!(d.state(0), "done");
}

#[test]
fn a_model_that_does_not_load_stops_the_queue() {
    let d = plain("q-load", &["a.m4a"]);
    d.fake.on("load", |_| broken("видеокарта недоступна"));
    d.run();
    assert_eq!(types(&d), ["loading", "fatal", "idle"]);
    assert!(d.events.of(&["fatal"])[0]["text"].as_str().unwrap().contains("видеокарта") && d.state(0) == "queued");
}

/// Раньше: порядок сменили, пока грузилась модель, – первой всё равно шла прежняя запись.
#[test]
fn the_order_changed_while_the_model_loads_counts() {
    let d = plain("q-order-loading", &["a.m4a", "b.mp4"]);
    let (q, last) = (d.queue.clone(), d.item(1).id);
    d.fake.on("load", move |_| { q.move_to(&last, 0); Ok(()) });
    d.run();
    let started: Vec<_> = d.events.of(&["start"]).iter().map(|e| e["id"].clone()).collect();
    assert_eq!(started, [d.item(0).id, d.item(1).id]);
}

/// Раньше: пока копировалась папка больших видео, «Стоп» диктофона ждал конца копирования.
#[test]
fn a_dictaphone_recording_does_not_wait_for_others_being_copied() {
    let d = plain("q-copying", &[]);
    let own = d.dir.join("встреча").join("встреча.m4a");
    results::write(&own, "звук").unwrap();
    let copying = d.queue.adding.lock().unwrap();
    let t = places::spawn({ let q = d.queue.clone(); move || q.add(&[own], true, None).items.len() });
    wait_for("запись в очереди", || t.is_finished());
    assert_eq!(t.join().unwrap(), 1);
    drop(copying);
}

/// Раньше сбой при загрузке модели запирал очередь: «Начать» до перезапуска программы не помогало.
#[test]
fn after_a_crash_while_loading_the_queue_can_be_started_again() {
    let d = plain("q-load-panic", &["a.m4a"]);
    d.fake.on("load", |_| panic!("сбой в движке"));
    d.run();
    assert_eq!(types(&d), ["loading", "fatal", "idle"]);
    d.fake.off("load");
    assert!(d.worker.reset());
    d.run();
    assert_eq!(d.state(0), "done");
}

/// Раньше после сбоя распознавания следующие записи шли на той же, возможно испорченной модели.
#[test]
fn after_a_failure_the_model_is_loaded_again() {
    for (name, crash) in [("q-crash", true), ("q-engine", false)] {
        let d = plain(name, &["a.m4a", "b.mp4"]);
        let n = Arc::new(AtomicUsize::new(0));
        d.fake.on("text", move |_| if n.fetch_add(1, Ordering::Relaxed) > 0 { Ok(()) } else if crash { panic!("сбой в движке") } else { broken("память видеокарты кончилась") });
        d.run();
        assert_eq!((d.state(0), d.state(1)), ("error".into(), "done".into()));
        assert_eq!(d.fake.took("load").len(), 2);
        let progress = std::fs::read_to_string(results::recording_file(&d.item(0).path, results::PROGRESS)).unwrap();
        assert!(progress.contains("Ошибка"), "{progress}"); // и в файле хода – не вечное «распознаётся»
    }
}

/// Раньше ошибка посреди записи выбрасывала всё распознанное, повтор начинал с нуля.
#[test]
fn an_error_in_the_middle_keeps_what_is_recognized() {
    let d = plain("q-middle", &["a.m4a"]);
    d.fake.on("text", |i| if i == "2" { broken("память кончилась") } else { Ok(()) });
    d.run();
    assert_eq!(d.state(0), "error");
    let text = d.row(0)["error"].as_str().unwrap().to_string();
    assert!(text.contains("память кончилась") && text.contains("00:00:40"), "{text}");
    d.fake.off("text");
    d.fake.took("");
    d.worker.retry(&d.id(0));
    assert_eq!(d.state(0), "paused");
    d.run();
    assert_eq!((d.state(0), d.text(0, TEXT), d.fake.took("text")), ("done".into(), FULL.into(), vec!["2".to_string()]));
}

// ---------------------------------------------------------------- «Заново» и повтор

#[test]
fn a_missing_file_and_starting_over() {
    let d = plain("q-restart", &["a.m4a", "b.mp4"]);
    d.run();
    std::fs::remove_file(&d.item(1).path).unwrap();
    assert_eq!((d.state(0), d.state(1)), ("done".into(), "missing".into()));
    d.worker.restart(&d.id(0));
    assert_eq!(d.state(0), "queued");
    d.fake.took("");
    d.run();
    assert_eq!((d.state(0), d.item(0).restart, d.fake.took("text").len()), ("done".into(), false, 3));
}

/// Раньше «Заново», остановленное на полпути, обещало продолжить с места, а начинало с нуля.
#[test]
fn starting_over_stopped_halfway_goes_on_from_its_place() {
    let d = plain("q-redo", &["a.m4a"]);
    d.run();
    d.worker.restart(&d.id(0));
    let w = d.worker.clone();
    d.fake.on("text", move |i| { if i == "1" { w.stop_now(); } Ok(()) });
    d.run();
    let said = d.events.of(&["stopped"])[0]["text"].as_str().unwrap().to_string();
    assert!(said.contains("продолжит") && said.contains("не тронут"), "{said}");
    assert_eq!((d.state(0), d.item(0).restart, d.text(0, TEXT)), ("paused".into(), true, FULL.into())); // прежний результат цел, но переделать ещё надо
    d.fake.off("text");
    d.fake.took("");
    d.run();
    assert_eq!((d.state(0), d.item(0).restart, d.fake.took("text")), ("done".into(), false, vec!["1".to_string(), "2".into()]));
    assert!(!d.res(0).path(PARTIAL).exists());

    // «Заново» ещё раз, посреди остановленного «Заново», – действительно с начала
    d.worker.restart(&d.id(0));
    let w = d.worker.clone();
    d.fake.on("text", move |i| { if i == "1" { w.stop_now(); } Ok(()) });
    d.run();
    d.fake.off("text");
    d.worker.restart(&d.id(0));
    assert_eq!(d.state(0), "queued");
    d.fake.took("");
    d.run();
    assert_eq!(d.fake.took("text").len(), 3);
}

/// Место, записанное до «Заново», к новому прогону не относится.
#[test]
fn starting_over_ignores_an_older_place() {
    let d = plain("q-redo-old", &["a.m4a"]);
    let w = d.worker.clone();
    d.fake.on("text", move |i| { if i == "2" { w.stop_now(); } Ok(()) });
    d.run();
    d.fake.off("text");
    d.queue.edit(&d.id(0), |i| i.restart = true);
    assert_eq!(d.state(0), "queued");
    d.fake.took("");
    d.run();
    assert_eq!(d.fake.took("text").len(), 3);
}

#[test]
fn an_error_in_roles_wins_over_the_saved_place_and_retry_does_only_roles() {
    let d = Desk::new("q-roles", &["a.m4a"]);
    d.fake.on("roles", |_| broken("роли упали"));
    d.run();
    assert_eq!(d.state(0), "error");
    assert!(d.row(0)["error"].as_str().unwrap().contains("роли упали"));
    d.fake.off("roles");
    d.fake.took("");
    d.worker.retry(&d.id(0));
    d.run();
    assert_eq!((d.state(0), d.fake.took("text").len()), ("done".into(), 0));
}

/// Раньше запись, чьи спикеры не записались (файл открыт в Word), показывалась готовой со старым текстом.
#[test]
#[cfg(windows)]
fn results_that_could_not_be_written_are_an_error_not_done() {
    use std::os::windows::fs::OpenOptionsExt;
    let d = Desk::new("q-locked", &["a.m4a"]);
    d.run();
    for kind in [AUTO, SPEAKERS] {
        d.worker.restart(&d.id(0));
        let held = std::fs::OpenOptions::new().read(true).share_mode(1).open(d.res(0).path(kind)).unwrap();
        d.run();
        assert_eq!(d.state(0), "error", "{kind}");
        assert!(d.row(0)["error"].as_str().unwrap().contains("открыт в другой программе"));
        drop(held);
        d.fake.took("");
        d.worker.retry(&d.id(0));
        d.run();
        assert_eq!((d.state(0), d.fake.took("text").len()), ("done".into(), 0), "{kind}"); // распознавать заново незачем
    }
}

#[test]
fn retry_is_not_answered_by_another_models_transcript() {
    let d = plain("q-retry", &["a.m4a"]);
    results::write(&Res::of(&d.item(0).path, "whisper-medium").path(TEXT), "да\n").unwrap();
    d.queue.edit(&d.id(0), |i| i.error = "память кончилась".into());
    d.worker.retry(&d.id(0));
    assert_eq!((d.item(0).error, d.state(0)), (String::new(), "queued".into()));
}

// ---------------------------------------------------------------- чем распознавать

/// Раньше очередь с выбранной видеокартой, которой больше нет, не запускалась вовсе.
#[test]
fn without_the_chosen_video_card_the_processor_is_used() {
    let d = plain("q-card", &["a.m4a"]);
    d.queue.set_options(&json!({"device": "vulkan"}));
    d.fake.card.store(false, Ordering::Relaxed);
    d.run();
    assert_eq!((d.state(0), d.queue.opts().device, d.fake.took("load")), ("done".into(), "cpu".into(), vec![format!("{} cpu", asr::TAG)]));
    assert!(d.events.of(&["queue"])[0]["message"].as_str().unwrap().contains("на процессоре"));
    d.fake.card.store(true, Ordering::Relaxed);
    d.queue.set_options(&json!({"device": "vulkan"}));
    d.worker.restart(&d.id(0));
    d.run();
    assert_eq!(d.fake.took("load"), [format!("{} vulkan", asr::TAG)]);
}

/// Раньше о том, что моделей разметки нет, узнавали после часа распознавания.
#[test]
fn without_roles_models_speakers_are_refused_before_the_work() {
    let d = Desk::new("q-noroles", &["a.m4a"]);
    std::fs::remove_dir_all(places::models().unwrap().join("diar")).unwrap();
    d.run();
    assert!(d.state(0) == "error" && d.row(0)["error"].as_str().unwrap().contains("Настройки → Модели"));
    assert!(d.fake.took("text").is_empty());
    crate::testing::have(&[models::ROLES]);
    d.worker.retry(&d.id(0));
    d.run();
    assert_eq!(d.state(0), "done");
}

#[test]
fn another_model_does_not_cancel_a_ready_transcript() {
    let d = Desk::new("q-models", &["a.m4a"]);
    d.run();
    let old = d.res(0);
    d.queue.set_options(&json!({"asr": "whisper", "model": "medium"}));
    let row = d.row(0);
    assert_eq!((d.state(0), row["result"].clone(), row["recognized"].clone(), row["reviews"].clone()), ("done".into(), json!(asr::TAG), json!([asr::TAG]), json!([asr::TAG])));
    assert_eq!((d.worker.result_of(&d.id(0), ""), d.worker.result_of(&d.id(0), asr::TAG)), (Some(old.clone()), Some(old.clone())));
    d.worker.restart(&d.id(0)); // «Заново» – уже выбранной моделью
    assert_eq!((d.state(0), d.worker.result_of(&d.id(0), "")), ("queued".into(), None));
    let (w, id) = (d.worker.clone(), d.id(0));
    d.fake.on("text", move |_| {
        assert_eq!(w.result_of(&id, "whisper-medium"), None); // вот-вот заменится
        assert_eq!(w.result_of(&id, asr::TAG), Some(old.clone()));
        Ok(())
    });
    d.run();
    assert_eq!((d.state(0), d.row(0)["recognized"].as_array().unwrap().len(), d.worker.result_of("нет", asr::TAG)), ("done".into(), 2, None));
}

#[test]
fn text_without_speakers_is_not_ready_when_speakers_are_asked() {
    let d = Desk::new("q-nospk", &["a.m4a"]);
    results::write(&Res::of(&d.item(0).path, "whisper-medium").path(TEXT), "да\n").unwrap();
    assert_eq!(d.state(0), "queued");
    d.queue.set_options(&json!({"speakers": false}));
    assert_eq!(d.state(0), "done");
}

#[test]
fn only_finished_texts_of_this_recording_count() {
    let d = plain("q-versions", &["встреча.m4a"]);
    let dir = d.dir.join("встреча");
    let put = |p: &str, text: &str| results::write(&dir.join(p), text).unwrap();
    put("gigaam-v4-rnnt/встреча – text.txt", "текст\n");
    put("whisper-medium/встреча – text.txt", "текст\n[остановлено на 00:00:10: дальше запись пока не распознана]\n");
    put("whisper-small/встреча – speakers.txt", "роли\n"); // роли без текста – не в счёт
    put("gigaam-v4-ctc/встреча 2 – text.txt", "другая запись\n");
    put("заметки/встреча – text.txt", "не модель\n");
    assert_eq!(d.row(0)["recognized"], json!(["gigaam-v4-rnnt"]));
}

// ---------------------------------------------------------------- участники

#[test]
fn who_is_found_and_who_is_not() {
    let d = Desk::new("q-found", &["a.m4a"]);
    d.queue.edit(&d.id(0), |i| (i.people, i.expected) = (vec!["Анна".into(), "Вера".into()], vec!["Борис".into(), "анна".into()]));
    d.run();
    assert_eq!((d.row(0)["found"].clone(), d.row(0)["lost"].clone()), (json!(["Анна", "Вера"]), json!(["Борис"])));
    let p = d.res(0).path(SPEAKERS);
    results::write(&p, "# a\n\n- Борис: 00:00:05 речи, голос 180 Гц\n- Спикер 2: 00:00:02 речи\n\n[00:00:01] Борис: - да\n").unwrap();
    assert_eq!((d.row(0)["found"].clone(), d.row(0)["lost"].clone()), (json!(["Борис", "Спикер 2"]), json!(["Анна", "Вера"]))); // правки – сразу видны
}

#[test]
fn a_person_keeps_the_number_when_someone_before_has_no_turns() {
    let d = Desk::new("q-numbers", &["a.m4a"]);
    d.run();
    let res = d.res(0);
    assert_eq!(d.row(0)["numbers"], json!([0, 1]));
    let turn = |spk: usize| json!({"spk": spk, "words": [{"w": " да", "s": spk, "e": spk + 1}]});
    let data = json!({"title": "a", "speakers": [{"name": "Анна"}, {"name": "Борис"}, {"name": "Вера"}], "turns": [turn(0), turn(2)]});
    results::write(&res.path(REVIEW), &places::pretty(&data)).unwrap();
    crate::transcript::write_speakers(&res, &data).unwrap();
    assert_eq!((d.row(0)["found"].clone(), d.row(0)["numbers"].clone()), (json!(["Анна", "Вера"]), json!([0, 2])));
    results::write(&res.path(SPEAKERS), "# a\n\n- Глеб: 00:00:05 речи\n\n[00:00:01] Глеб: да\n").unwrap(); // поменяли в самом тексте
    assert_eq!(d.row(0)["numbers"], json!([0]));
}

#[test]
fn participants_change_only_while_the_recording_waits() {
    let d = Desk::new("q-block", &["a.m4a", "b.mp4"]);
    let change = |i: usize| d.worker.change_people(&d.id(i), || "поменяли".into());
    assert_eq!(change(0), "поменяли");
    d.queue.set_options(&json!({"speakers": false}));
    assert!(change(0).contains("Спикеры") && !d.worker.needs_speakers());
    d.queue.edit(&d.id(0), |i| i.speakers = Some(true)); // своя настройка записи важнее общей
    assert!(change(0) == "поменяли" && d.worker.needs_speakers());
    let (w, id) = (d.worker.clone(), d.id(0));
    d.fake.on("text", move |_| {
        if w.running().as_deref() == Some(&id) {
            assert!(w.change_people(&id, || panic!("нельзя")).contains("распознаётся"));
        }
        Ok(())
    });
    d.run();
    assert!(change(0).contains("«Правках»") && d.row(0)["people_block"].as_str().unwrap().contains("готова"));
    assert_eq!((d.res(0).path(SPEAKERS).exists(), d.res(1).path(SPEAKERS).exists()), (true, false));
    assert!(d.worker.change_people("нет", String::new).contains("больше нет"));
    d.queue.set_options(&json!({"speakers": true}));
    d.queue.edit(&d.id(1), |i| (i.speakers, i.restart) = (Some(false), true));
    assert!(!d.worker.needs_speakers()); // ждёт только запись без спикеров: модели разметки ей не нужны
}

// ---------------------------------------------------------------- оценка времени и прежние версии

#[test]
fn time_left_comes_from_the_log_of_runs() {
    let d = plain("q-eta", &["a.m4a", "b.mp4"]);
    assert_eq!((d.row(0)["eta_basis"].clone(), d.worker.snapshot()["eta_total"].as_f64().unwrap() > 0.0), (json!("prior"), true));
    results::write(&places::runs(), &(json!({"asr": asr::TAG, "device": "cpu", "audio_sec": 60, "text_sec": 6}).to_string() + "\n")).unwrap();
    assert_eq!(d.row(0)["eta_basis"], "runs");
    std::fs::remove_file(places::runs()).unwrap();
    d.run();
    let runs = estimate::load_runs(); // прогон без остановок – в журнал
    assert_eq!((runs.len(), runs[0]["audio_sec"].as_f64(), runs[0]["asr"].as_str()), (2, Some(60.0), Some(asr::TAG)));
}

#[test]
fn estimates_from_runs_scaled_or_prior() {
    let run = json!({"asr": asr::TAG, "device": "cpu", "audio_sec": 100, "text_sec": 20, "roles_sec": 19, "clusters": -1});
    let runs = [run];
    let e = |key: &str, device: &str, speakers: bool, clusters: i64, done: f64, runs: &[Value]| { let (s, b) = estimate::estimate(100.0, key, device, speakers, clusters, done, runs); (s.round() as i64, b) };
    assert_eq!(e(asr::TAG, "cpu", false, -1, 0.0, &[]).1, "prior");
    assert_eq!(e(asr::TAG, "cpu", false, -1, 0.0, &runs), (21, "runs"));
    assert_eq!(e("whisper-medium", "cpu", false, -1, 0.0, &runs), ((1.0 + 20.0 / 0.88 * 9.3_f64).round() as i64, "scaled"));
    assert_eq!(e(asr::TAG, "vulkan", false, -1, 0.0, &runs).1, "prior"); // другое устройство
    assert_eq!(e(asr::TAG, "cpu", false, -1, 0.5, &runs), (11, "runs"));
    assert_eq!(e(asr::TAG, "cpu", true, -1, 0.0, &runs), (40, "runs"));
    assert_eq!(e(asr::TAG, "cpu", true, 1, 0.0, &runs).1, "prior"); // записи с одним человеком считаются отдельно
}

#[test]
fn a_recording_of_an_old_queue_moves_into_its_folder_before_the_run() {
    let dir = home("q-old");
    crate::testing::have(&[asr::TAG]);
    let rec = recording(&dir, "a.m4a");
    results::write(&places::queue(), &json!({"version": 1, "options": {"speakers": false}, "items": [{"path": rec}]}).to_string()).unwrap();
    let q = Arc::new(Queue::with(Arc::new(Tool(Fake::new()))));
    let w = Worker::new(q.clone(), Arc::new(|_| {}));
    w.start();
    w.wait(10);
    let item: Item = q.lock().items[0].clone();
    assert_eq!(item.path, dir.join("a").join("a.m4a"));
    assert!(rec.exists() && Res::of(&item.path, asr::TAG).path(TEXT).exists() && !dir.join(asr::TAG).exists());
    assert_eq!(w.snapshot()["items"][0]["state"], "done");
}
