//! Скачивание моделей и «Начать», которому их не хватает.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use serde_json::{json, Value};

use crate::testing::{broken, home, wait_for, Window};
use crate::{asr, models, places, results};

/// Окно без единой модели; в очереди – одна запись.
fn bare(name: &str) -> Window {
    let w = Window::open(home(name));
    w.add("а.m4a");
    w
}

fn jobs(w: &Window) -> Value {
    w.ask("snapshot", json!([]))["downloads"].clone()
}

fn settled(w: &Window) {
    wait_for("конец скачивания", || jobs(w) == json!({"jobs": [], "pct": 0, "auto": false}));
}

fn gate(w: &Window) -> Arc<AtomicBool> {
    let held = Arc::new(AtomicBool::new(true));
    let h = held.clone();
    w.fake.on("fetch", move |_| { wait_for("отпустят скачивание", || !h.load(Ordering::Relaxed)); Ok(()) });
    held
}

#[test]
fn missing_models_block_the_start_and_are_listed() {
    let w = bare("m-missing");
    let need = || w.ask("snapshot", json!([]))["missing"].as_array().unwrap().iter().map(|x| (x["key"].as_str().unwrap().to_string(), x["field"].as_str().unwrap().to_string())).collect::<Vec<_>>();
    assert_eq!(need(), [(asr::TAG.to_string(), "model".to_string()), (models::ROLES.into(), "speakers".into())]);
    assert_eq!(w.ask("start", json!([])), "Скачайте модель GigaAM v4, модели определения спикеров: Настройки → Модели");
    w.ask("set_options", json!([{"speakers": false}]));
    assert!(need().len() == 1 && !w.busy());
}

#[test]
fn download_and_start() {
    let w = bare("m-auto");
    let held = gate(&w);
    assert_eq!(w.ask("start", json!([true])), "");
    assert_eq!(jobs(&w), json!({"jobs": [asr::TAG, models::ROLES], "pct": 0, "auto": true}));
    assert_eq!(w.ask("start", json!([])), "Дождитесь, пока скачается модель");
    assert_eq!(w.ask("delete_model", json!([asr::TAG])), json!({"error": "Идёт скачивание модели"}));
    assert!(w.ask("choose_dir", json!(["models"]))["error"].is_string() && !w.busy());
    held.store(false, Ordering::Relaxed);
    wait_for("распознано", || w.items()[0]["state"] == "done");
    settled(&w);
    assert!(w.events.of(&["download"]).iter().any(|e| e["pct"] == 39)); // 100 из 256 МБ
    let rows = w.ask("models", json!([]))["rows"].clone();
    let have: Vec<&str> = rows.as_array().unwrap().iter().filter(|r| r["downloaded"] == true).map(|r| r["key"].as_str().unwrap()).collect();
    assert_eq!((have, rows.as_array().unwrap().len()), (vec![asr::TAG, models::ROLES], 7));
}

#[test]
fn a_cancelled_download_starts_nothing() {
    let w = bare("m-cancel");
    let held = gate(&w);
    w.ask("start", json!([true]));
    w.ask("cancel_download", json!([models::ROLES]));
    assert_eq!(jobs(&w), json!({"jobs": [asr::TAG], "pct": 0, "auto": false})); // без нужной модели очередь сама не начнётся
    w.ask("download_model", json!([models::ROLES]));
    w.ask("stop_now", json!([])); // «Стоп»: сама очередь уже не ждёт, а поставленное руками качается
    held.store(false, Ordering::Relaxed);
    wait_for("поток скачивания", || w.ask("start", json!([])) != "Дождитесь, пока скачается модель");
    wait_for("конец", || !w.busy());

    let w = bare("m-stop");
    let held = gate(&w);
    w.ask("start", json!([true]));
    w.ask("stop_now", json!([])); // «Стоп», пока очередь ждёт скачивания
    held.store(false, Ordering::Relaxed);
    settled(&w);
    assert!(!w.busy() && !models::downloaded(asr::TAG, &places::models().unwrap()));
}

/// Отменённое скачивание ещё ждёт ответа сервера: «Начать» дождётся его, а «Скачать и начать» начнёт следом.
#[test]
fn start_waits_for_a_cancelled_download_to_let_go() {
    let w = Window::new("m-let-go");
    w.add("а.m4a");
    let held = gate(&w);
    assert_eq!(w.ask("download_model", json!(["whisper-small"])), "");
    wait_for("скачивание началось", || !w.fake.took("fetch").is_empty());
    w.ask("cancel_download", json!(["whisper-small"]));
    assert_eq!(w.ask("start", json!([])), "Дождитесь, пока скачается модель");
    assert_eq!(w.ask("start", json!([true])), "");
    assert!(!w.busy());
    held.store(false, Ordering::Relaxed);
    wait_for("распознано", || w.items()[0]["state"] == "done");
}

#[test]
fn a_failed_download_is_told_about_and_starts_nothing() {
    let w = bare("m-failed");
    w.fake.on("fetch", |_| broken("нет подключения к интернету"));
    w.ask("start", json!([true]));
    settled(&w);
    assert!(w.events.of(&["models"]).iter().any(|e| e["text"] == "Не удалось скачать: нет подключения к интернету") && !w.busy());
    assert_eq!(w.ask("download_model", json!(["нет такой"])), "Нет такой модели");
}

#[test]
fn deleting_a_model_keeps_what_the_others_need() {
    let w = Window::new("m-delete");
    let d = places::models().unwrap();
    results::write(&d.join("моё.txt"), "не программы").unwrap();
    let part = places::with_suffix(&models::paths("whisper-small", &d)[0], ".part");
    results::write(&part, "половина").unwrap();
    assert_eq!(w.ask("delete_model", json!(["whisper-small"]))["message"], ""); // и недокачанное
    assert!(!part.exists());
    w.ask("delete_model", json!([asr::TAG]));
    assert!(!models::downloaded(asr::TAG, &d) && models::downloaded(models::ROLES, &d) && d.join("моё.txt").exists());
}

/// Раньше: «Начать» и «Удалить» одновременно – очередь запускалась с моделью, которую удаляют.
#[test]
fn start_and_delete_at_once_never_both_succeed() {
    for i in 0..8 {
        let w = Arc::new(Window::new(&format!("m-race-{i}")));
        w.add("а.m4a");
        let delete = places::spawn({ let w = w.clone(); move || w.ask("delete_model", json!([asr::TAG])) });
        let start = w.ask("start", json!([]));
        let deleted = delete.join().unwrap();
        wait_for("конец", || !w.busy());
        if start == "" && deleted.get("error").is_none() { // сначала распозналось, потом удалилась
            assert_eq!(w.items()[0]["state"], "done");
        }
        assert!(w.items()[0]["state"] != "error", "{start} {deleted}");
    }
}
