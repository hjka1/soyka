//! Обновление: новая версия находится, скачивается, проверяется по подписи и ставится, только когда ничего не идёт.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use crate::places;
use crate::testing::{broken, wait_for, Window};

/// Установщик «installer 9.9.9», подписанный ключом для тестов как версия 9.9.9.
const SIGNATURE: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVTbGJ5N3dPT2ZNelVGL1lxd2h0T2dRQjJUSGR3TDRJUlV1T1M0WWdxWktQb1NqdW9CRXc0QkFMWVJ3VnpsNGtDcWMxQVRLN1ZPYVFOL0JiSHNHSzlFQVF0WDJpUjdXc0FnPQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxNzk4MjQzMzg0CWZpbGU6U295a2FfOS45LjlfeDY0LXNldHVwLmV4ZQl2ZXJzaW9uOjkuOS45CjVNK3J6TmNxT0hiRUdaL04wN2dtanhLT3VVd1k5S3UreUN2dldueEhhb3hwS0JNV1JzdlFRTWJ3a28vZmhaME5lVU9XOFpndjUyeGVtYWlnU3RCckNnPT0K";
const NOW: &str = env!("CARGO_PKG_VERSION");

fn release(w: &Window, version: &str, setup: &str) {
    *w.fake.setup.lock().unwrap() = setup.into();
    *w.fake.feed.lock().unwrap() = json!({"version": version, "platforms": {"windows-x86_64": {"url": "https://x/setup.exe", "signature": SIGNATURE, "size": setup.len()}}}).to_string();
}

fn state(w: &Window) -> Value {
    w.ask("updates", json!([]))
}

fn kind(w: &Window) -> String {
    state(w)["kind"].as_str().unwrap().into()
}

/// Проверить, скачать и дождаться конца.
fn download(w: &Window) {
    w.ask("update_check", json!([]));
    assert_eq!(kind(w), "found");
    w.ask("update_get", json!([]));
    wait_for("скачается", || kind(w) != "loading");
}

fn install(w: &Window) -> String {
    w.ask("update_install", json!([])).as_str().unwrap().into()
}

#[test]
fn a_new_version_is_found_downloaded_and_run_after_closing() {
    let w = Window::new("u-new");
    assert_eq!((kind(&w), state(&w)["version"].clone()), (String::new(), json!(NOW)));
    release(&w, NOW, "");
    w.ask("update_check", json!([]));
    assert_eq!(kind(&w), "fresh");
    release(&w, "0.0.1", "");
    w.ask("update_check", json!([]));
    assert_eq!(kind(&w), "fresh");

    release(&w, "9.9.9", "installer 9.9.9");
    download(&w);
    let s = state(&w);
    assert_eq!((&s["kind"], &s["next"], &s["error"]), (&json!("ready"), &json!("9.9.9"), &json!("")));
    assert_eq!(w.fake.took("save"), ["https://x/setup.exe"]);
    w.ask("update_check", json!([])); // скачанное не теряется
    assert_eq!((kind(&w), w.api.update_to_run()), ("ready".into(), None));
    assert_eq!(install(&w), "");
    let setup = w.api.update_to_run().unwrap();
    assert_eq!((std::fs::read(&setup).unwrap(), setup.file_name().unwrap().to_str()), (b"installer 9.9.9".to_vec(), Some("Soyka_9.9.9_x64-setup.exe")));

    // закрыли, не поставив: второй раз не скачивается
    let again = Window::open(w.dir.clone());
    release(&again, "9.9.9", "installer 9.9.9");
    download(&again);
    assert_eq!((kind(&again), again.fake.took("save").len()), ("ready".into(), 0));
}

#[test]
fn a_foreign_installer_is_never_run() {
    let w = Window::new("u-foreign");
    let refused = |w: &Window, why: &str| {
        let s = state(w);
        assert!(s["kind"] == "found" && s["error"].as_str().unwrap().contains(why), "{s}");
        assert!(!install(w).is_empty() && w.api.update_to_run().is_none());
    };
    release(&w, "9.9.9", "installer 6.6.6"); // подменили файл
    download(&w);
    refused(&w, "не совпал");
    release(&w, "9.9.10", "installer 9.9.9"); // настоящий, но под видом другой версии
    download(&w);
    refused(&w, "не совпал");
    release(&w, "9.9.9", "installer 9.9.9");
    download(&w);
    std::fs::write(places::home().join("updates").join("Soyka_9.9.9_x64-setup.exe"), "чужое").unwrap(); // уже после проверки
    assert!(install(&w).contains("ещё раз"));
    refused(&w, "подпись");
}

#[test]
fn it_waits_for_the_work() {
    let w = Window::new("u-busy");
    release(&w, "9.9.9", "installer 9.9.9");
    assert!(install(&w).contains("не скачано"));
    download(&w);
    w.add("а.m4a");
    let held = w.hold_run();
    assert!(install(&w).contains("остановите очередь"));
    held.store(false, Ordering::Relaxed);
    wait_for("конец очереди", || !w.busy());
    w.ask("rec_start", json!([]));
    assert!(install(&w).contains("остановите очередь, запись"));
    w.ask("rec_stop", json!([false]));
    wait_for("запись распознается", || !w.busy());
    assert!(w.api.update_to_run().is_none());
    wait_for("можно ставить", || install(&w).is_empty());
}

#[test]
fn a_failure_is_said_only_when_asked_and_a_download_is_cancelled() {
    let w = Window::new("u-fail");
    w.fake.on("page", |_| broken("нет сети"));
    w.ask("update_check", json!([]));
    let s = state(&w);
    assert_eq!((&s["kind"], &s["error"]), (&json!(""), &json!("Не удалось проверить обновления: нет сети")));
    w.fake.off("page");
    release(&w, "9.9.9", "installer 9.9.9");
    let api = w.api.clone();
    w.fake.on("save", move |_| { api.call("update_cancel", vec![]).unwrap(); Ok(()) });
    download(&w);
    assert_eq!((kind(&w), state(&w)["error"].clone()), ("found".into(), json!("")));
    w.fake.on("save", |_| broken("связь прервалась"));
    download(&w);
    assert_eq!((kind(&w), state(&w)["error"].clone()), ("found".into(), json!("Не удалось скачать обновление: связь прервалась")));
    *w.fake.feed.lock().unwrap() = "<html>".into();
    w.ask("update_check", json!([]));
    assert!(kind(&w) == "found" && state(&w)["error"].as_str().unwrap().contains("не прочитался"));

    let w = Window::new("u-later"); // связь появилась: прежняя ошибка не остаётся
    w.fake.on("page", |_| broken("нет сети"));
    w.ask("update_check", json!([]));
    assert_ne!(state(&w)["error"], "");
    w.fake.off("page");
    release(&w, "9.9.9", "installer 9.9.9");
    w.api.watch_updates();
    wait_for("найдётся сама", || kind(&w) == "found");
    assert_eq!(state(&w)["error"], "");
}

#[test]
fn a_check_asked_for_while_its_own_one_runs_is_answered() {
    let w = Window::new("u-both");
    let held = Arc::new(AtomicBool::new(true));
    let h = held.clone();
    w.fake.on("page", move |_| { while h.load(Ordering::Relaxed) { std::thread::sleep(Duration::from_millis(5)) } broken("нет сети") });
    w.api.watch_updates();
    wait_for("сама проверяет", || w.fake.took("page").len() == 1);
    assert_eq!(kind(&w), "");
    w.ask("update_check", json!([]));
    assert_eq!(kind(&w), "checking");
    held.store(false, Ordering::Relaxed);
    wait_for("ответит", || kind(&w).is_empty());
    assert!(state(&w)["error"].as_str().unwrap().contains("нет сети"));
}

#[test]
fn a_program_that_was_not_installed_does_not_look() {
    let w = Window::new("u-loose");
    w.fake.installed.store(false, Ordering::Relaxed);
    release(&w, "9.9.9", "installer 9.9.9");
    w.ask("update_check", json!([]));
    assert_eq!((kind(&w), state(&w)["installed"].clone(), w.fake.took("page").len()), (String::new(), json!(false), 0));
}

#[test]
fn the_program_looks_for_updates_itself_unless_told_not_to() {
    let w = Window::new("u-auto");
    release(&w, "9.9.9", "installer 9.9.9");
    assert_eq!(state(&w)["auto"], true);
    w.ask("update_auto", json!([false]));
    assert_eq!((state(&w)["auto"].clone(), Window::open(w.dir.clone()).ask("updates", json!([]))["auto"].clone()), (json!(false), json!(false)));
    w.api.watch_updates();
    std::thread::sleep(Duration::from_millis(50));
    assert_eq!((kind(&w), w.fake.took("page").len()), (String::new(), 0));
    assert_eq!((state(&w)["updated"].clone(), places::settings().unwrap()["version"].clone()), (json!(false), json!(NOW)));

    // прежний запуск был старой версией: сказать об этом один раз и убрать установщик
    places::save_settings(json!({"version": "0.0.9", "check_updates": null})).unwrap();
    let old = places::home().join("updates").join("Soyka_0.1.0_x64-setup.exe");
    crate::results::write(&old, "м").unwrap();
    let w = Window::open(w.dir.clone());
    release(&w, "9.9.9", "installer 9.9.9");
    w.api.watch_updates();
    wait_for("найдётся сама", || kind(&w) == "found");
    assert!(state(&w)["updated"] == true && !old.exists());
    let w = Window::open(w.dir.clone());
    w.api.watch_updates();
    assert_eq!(state(&w)["updated"], false);
}
