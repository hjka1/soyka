//! Диктофон: дорожки, текст на ходу, участники и передача записи в очередь, закрытие окна посреди записи
//! (test_recorder.py и диктофон из test_app.py).
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use crate::dictaphone::HOLD;
use crate::recorder::Recorder;
use crate::testing::{broken, folder, have, wait_for, Fake, Tool, Window};
use crate::{asr, models, people, places, results};

fn recorder(fake: &Arc<Fake>) -> Recorder {
    Recorder::new(Arc::new(Tool(fake.clone())))
}

fn files(p: &std::path::Path) -> Vec<String> {
    let mut v: Vec<String> = std::fs::read_dir(p.parent().unwrap()).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
    v.sort();
    v
}

/// Шаг, который ждёт, пока отпустят.
fn hold(fake: &Fake, step: &'static str) -> Arc<AtomicBool> {
    let held = Arc::new(AtomicBool::new(true));
    let h = held.clone();
    fake.on(step, move |_| { wait_for("отпустят", || !h.load(Ordering::Relaxed)); Ok(()) });
    held
}

fn go(held: &AtomicBool) {
    held.store(false, Ordering::Relaxed);
}

/// Окно с включённым текстом на ходу; модель загружена.
fn live(name: &str) -> Window {
    let w = Window::new(name);
    assert_eq!(w.ask("live_set", json!([true])), json!({"on": true}));
    wait_for("модель текста на ходу", || !w.events.of(&["live_loaded"]).is_empty());
    w
}

fn queue_state(w: &Window) -> (bool, bool) {
    let s = w.ask("snapshot", json!([]));
    (s["busy"] == true, s["paused"] == true)
}

fn last_said(w: &Window) -> Value {
    w.events.of(&["queue"]).last().unwrap()["message"].clone()
}

// ---------------------------------------------------------------- дорожки

#[test]
fn one_source_is_missing_and_the_other_is_recorded() {
    let (d, fake) = (folder("d-missing"), Fake::new());
    fake.on("open", |s| if s == "sys" { broken("нет устройства") } else { Ok(()) });
    let r = recorder(&fake);
    r.set_source("sys", false);
    let p = r.start(&d).unwrap();
    let s = r.state();
    assert_eq!((&s["recording"], &s["missing"], &s["on"]), (&json!(true), &json!({"sys": "нет устройства"}), &json!({"mic": true, "sys": false})));
    assert!(r.start(&d).unwrap_err().to_string().contains("уже идёт"));
    let (path, sec) = r.stop().unwrap();
    assert!(path == p && sec < 5.0 && fake.took("mix") == ["1 false"]);
    assert_eq!(files(&p), [results::name(&p)]); // дорожки убраны
    assert_eq!(r.state()["on"], json!({"mic": true, "sys": false})); // кнопки помнятся
    let second = r.start(&d).unwrap();
    assert!(second != p && results::stem(&second) == results::name(second.parent().unwrap()) && r.stop().is_ok());
}

#[test]
fn nothing_to_record() {
    let (d, fake) = (folder("d-nothing"), Fake::new());
    let r = recorder(&fake);
    fake.on("open", |_| broken("нет устройства"));
    assert!(r.start(&d).unwrap_err().to_string().contains("ни один источник"));
    assert_eq!(std::fs::read_dir(&d).unwrap().count(), 0); // пустой папки не остаётся
    r.set_source("mic", false);
    r.set_source("sys", false);
    assert!(r.start(&d).unwrap_err().to_string().contains("хотя бы один"));
}

#[test]
fn separate_tracks_are_kept_only_when_both_were_heard() {
    let (d, fake) = (folder("d-both"), Fake::new());
    let r = recorder(&fake);
    let take = |sys_on: bool, sys_loud: f32| {
        fake.loud.lock().unwrap()[1] = sys_loud;
        r.set_source("sys", sys_on);
        r.start(&d).unwrap();
        wait_for("звук", || r.state()["levels"]["mic"].as_f64().unwrap() > 0.0);
        std::thread::sleep(Duration::from_millis(30));
        r.stop().unwrap();
        fake.took("mix").remove(0)
    };
    assert_eq!((take(true, 0.1), take(false, 0.1), take(true, 0.0)), ("2 true".into(), "2 false".into(), "2 false".into())); // выключен; молчал
}

#[test]
fn a_failed_mix_keeps_the_tracks_and_a_lost_device_is_told_about() {
    let (d, fake) = (folder("d-mix"), Fake::new());
    fake.on("mix", |_| broken("ffmpeg не собрал запись"));
    let r = recorder(&fake);
    let p = r.start(&d).unwrap();
    fake.on("sample", |s| if s == "mic" { broken("наушники вынули") } else { Ok(()) });
    wait_for("скажут про микрофон", || r.state()["missing"]["mic"] == "наушники вынули");
    assert_eq!(r.state()["levels"]["mic"], 0.0);
    let e = r.stop().unwrap_err().to_string();
    let stem = results::stem(&p);
    let tracks = [format!("{stem}.mic.part.wav"), format!("{stem}.sys.part.wav")];
    assert!(e.contains("ffmpeg не собрал") && e.contains(&tracks[0]) && files(&p) == tracks, "{e}");
    // отвалившийся микрофон дополнен тишиной: дорожки одной длины
    let len = |n: &str| hound::WavReader::open(p.with_file_name(n)).unwrap().duration();
    assert!(len(&tracks[0]).abs_diff(len(&tracks[1])) <= 960, "{} {}", len(&tracks[0]), len(&tracks[1]));
}

// ---------------------------------------------------------------- запись -> очередь

#[test]
fn a_recording_goes_first_with_its_own_speakers_and_is_recognized() {
    let w = Window::new("d-first");
    w.ask("set_options", json!([{"speakers": false}]));
    w.add("а.m4a");
    let started = w.ask("rec_start", json!([]));
    assert!(started["recording"] == true && started["live"] == false && started["live_error"] == "", "{started}");
    let r = w.ask("rec_stop", json!([true]));
    wait_for("конец", || !w.busy());
    let first = &w.items()[0];
    assert_eq!((&first["id"], &first["speakers"], &r["message"]), (&r["id"], &json!(true), &json!("")));
    assert!(PathBuf::from(r["path"].as_str().unwrap()).exists() && w.items().iter().all(|i| i["state"] == "done"));

    models::paths(models::ROLES, &places::models().unwrap()).iter().for_each(|p| std::fs::remove_file(p).unwrap());
    w.ask("rec_start", json!([]));
    let r = w.ask("rec_stop", json!([true])); // «Спикеры» своей записи требуют моделей разметки
    assert!(r["message"].as_str().unwrap().contains("разметки голоса") && w.items()[0]["state"] == "queued" && !w.busy(), "{r}");
    assert!(w.ask("rec_stop", json!([true]))["error"].as_str().unwrap().contains("не идёт"));
}

/// Раньше: окно закрыли посреди записи – файл сохранялся, но в очередь не попадал.
#[test]
fn closing_the_window_puts_the_recording_into_the_queue() {
    let w = Window::new("d-close");
    w.ask("rec_start", json!([]));
    w.api.close();
    assert!(w.items().len() == 1 && !w.busy() && w.items()[0]["state"] == "queued");
    let again = Window::open(w.dir.clone()); // открыли снова – запись на месте
    assert_eq!(again.items()[0]["path"], w.items()[0]["path"]);
}

/// Раньше: «Стоп» и сразу закрыть окно – программа завершалась, не дождавшись, пока дорожки сведутся.
#[test]
fn closing_waits_for_the_stop_pressed_just_before() {
    let w = Arc::new(Window::new("d-stop-close"));
    let mixing = hold(&w.fake, "mix");
    w.ask("rec_start", json!([]));
    let stop = places::spawn({ let w = w.clone(); move || w.ask("rec_stop", json!([true])) });
    wait_for("запись закончилась", || w.ask("rec_state", json!([]))["recording"] == false);
    let close = places::spawn({ let w = w.clone(); move || w.api.close() });
    std::thread::sleep(Duration::from_millis(100));
    assert!(!close.is_finished() && w.items().is_empty());
    go(&mixing);
    let r = stop.join().unwrap();
    close.join().unwrap();
    assert!(r["id"] == w.items()[0]["id"] && !w.busy()); // распознавание уже не начинается
}

// ---------------------------------------------------------------- текст на ходу

#[test]
fn the_queue_waits_while_live_text_is_on() {
    let w = live("d-hold");
    w.add("а.m4a");
    w.ask("rec_start", json!([])); // текст на ходу пошёл до «Начать»
    assert_eq!(w.ask("start", json!([])), "");
    assert_eq!((last_said(&w), queue_state(&w)), (json!(HOLD), (true, true)));
    assert!(w.ask("resume", json!([])).as_str().unwrap().contains(HOLD) && queue_state(&w).1); // «Продолжить» – ждёт
    std::thread::sleep(Duration::from_millis(50));
    assert!(w.fake.took("text").is_empty());
    w.ask("live_set", json!([false])); // запись идёт дальше, а текст на ходу закончился – очередь пошла
    assert_eq!(last_said(&w), "");
    wait_for("конец", || !w.busy());
    assert_eq!(w.items()[0]["state"], "done");
    w.ask("rec_stop", json!([false]));
}

#[test]
fn live_text_does_not_lift_the_users_own_pause() {
    let w = live("d-pause");
    w.add("а.m4a");
    let held = w.hold_run();
    w.ask("pause", json!([]));
    go(&held);
    w.ask("rec_start", json!([]));
    assert_eq!(last_said(&w), HOLD);
    w.ask("live_set", json!([false]));
    assert_eq!(queue_state(&w), (true, true));
    assert_eq!((w.ask("resume", json!([])), queue_state(&w).1), (json!(""), false));
    wait_for("конец", || !w.busy());
    w.ask("rec_stop", json!([false]));
}

#[test]
fn live_text_switched_off_and_on_at_once_keeps_its_beginning() {
    let w = Arc::new(live("d-off-on"));
    w.ask("rec_start", json!([]));
    wait_for("звук пошёл в текст", || !w.fake.took("hear").is_empty());
    let closing = hold(&w.fake, "close"); // дописывает последние фразы – несколько секунд
    let set = |on: bool| places::spawn({ let w = w.clone(); move || w.ask("live_set", json!([on])) });
    let off = set(false);
    std::thread::sleep(Duration::from_millis(50));
    let on = set(true);
    std::thread::sleep(Duration::from_millis(50));
    go(&closing);
    off.join().unwrap();
    assert_eq!(on.join().unwrap(), json!({"on": true}));
    assert_eq!(w.fake.took("listen"), ["дальше"]); // второй сеанс знает, что слышал первый
    w.ask("rec_stop", json!([false]));
}

#[test]
fn live_text_needs_its_model() {
    let w = Window::new("d-need");
    std::fs::remove_dir_all(places::models().unwrap()).unwrap();
    let r = w.ask("live_set", json!([true]));
    assert!(r["on"] == false && r["need"] == format!("row-{}", asr::TAG) && r["error"].as_str().unwrap().contains("необходимо скачать"));
}

#[test]
fn a_recording_matters_more_than_live_text() {
    let w = Window::new("d-trouble");
    w.fake.on("load", |_| broken("мало памяти"));
    w.ask("live_set", json!([true]));
    wait_for("ошибка загрузки", || !w.events.of(&["live"]).is_empty());
    let r = w.ask("rec_start", json!([])); // пишем без текста
    assert!(r["recording"] == true && r["live"] == false && r["live_error"].as_str().unwrap().contains("мало памяти"), "{r}");
    w.fake.off("load");
    assert_eq!(w.ask("live_set", json!([true])), json!({"on": true})); // вторая попытка, посреди записи
    w.fake.on("hear", |_| broken("не успевает"));
    wait_for("сеанс отцепился", || w.events.of(&["live"]).iter().any(|e| e["text"] == "не успевает") && !w.fake.took("close").is_empty());
    assert_eq!(w.ask("rec_state", json!([]))["recording"], true); // запись идёт дальше
    w.fake.off("hear");
    assert!(w.ask("rec_stop", json!([false]))["id"].is_string());
}

/// Раньше: модель текста на ходу держала свои файлы, и её «Удалить» молча не удавалось.
#[test]
fn a_model_in_use_by_live_text_is_not_deleted() {
    let w = live("d-unload");
    w.ask("rec_start", json!([]));
    assert!(w.ask("delete_model", json!([asr::TAG]))["error"].as_str().unwrap().contains("текстом на ходу"));
    w.ask("live_set", json!([false]));
    w.ask("rec_stop", json!([false]));
    wait_for("конец", || !w.busy());
    assert_eq!(w.ask("delete_model", json!([asr::TAG]))["message"], "");
    assert!(w.ask("live_set", json!([true]))["on"] == false);
    have(&[asr::TAG]);
    w.fake.took("");
    w.ask("live_set", json!([true])); // скачали снова – загружается заново
    wait_for("загрузка", || w.events.of(&["live_loaded"]).len() == 2);
}

/// Раньше: модели разметки скачали после включения текста на ходу – подписей по голосу не было до перезапуска.
#[test]
fn voice_labels_appear_once_their_models_are_downloaded() {
    let w = Window::new("d-stale");
    let roles = models::paths(models::ROLES, &places::models().unwrap());
    roles.iter().for_each(|p| std::fs::remove_file(p).unwrap());
    w.fake.by_voice.store(false, Ordering::Relaxed);
    w.ask("live_set", json!([true]));
    wait_for("модель", || w.events.of(&["live_loaded"]).len() == 1);
    assert_eq!(w.ask("live_people", json!([]))["voices"], false);
    have(&[models::ROLES]);
    w.fake.by_voice.store(true, Ordering::Relaxed);
    let r = w.ask("rec_start", json!([]));
    assert!(r["live"] == true && w.ask("live_people", json!([]))["voices"] == true, "{r}");
    w.ask("rec_stop", json!([false]));
}

/// Раньше: модель голоса скачана, но не работает – текст на ходу загружался заново перед каждой записью, и начало пропадало.
#[test]
fn a_voice_model_that_does_not_work_is_not_loaded_before_every_recording() {
    let w = Window::new("d-no-voice");
    w.fake.by_voice.store(false, Ordering::Relaxed);
    w.ask("live_set", json!([true]));
    wait_for("модель", || w.events.of(&["live_loaded"]).len() == 1);
    for _ in 0..2 {
        assert_eq!(w.ask("rec_start", json!([]))["live"], true);
        w.ask("rec_stop", json!([false]));
        wait_for("конец", || !w.busy());
    }
    assert_eq!(w.events.of(&["live_loaded"]).len(), 1);
}

// ---------------------------------------------------------------- участники

fn labels(r: &Value) -> Vec<&str> {
    r["rows"].as_array().unwrap().iter().map(|x| x["label"].as_str().unwrap()).collect()
}

#[test]
fn participants_of_the_recording_go_to_its_queue_item() {
    let w = live("d-people");
    w.ask("set_me", json!(["Миша"]));
    places::write_bytes(&places::voices().join("Анна.npy"), &people::to_npy(&[vec![1.0, 0.0]])).unwrap();
    let r = w.ask("live_add", json!(["Анна"]));
    assert_eq!(labels(&r), ["Анна"]);
    for bad in ["Анна/К", "CON"] {
        let r = w.ask("live_add", json!([bad]));
        assert!(!r["error"].as_str().unwrap().is_empty() && labels(&r) == ["Анна"], "{bad}");
    }
    *w.fake.talk.lock().unwrap() = vec![vec![0.0, 1.0], vec![1.0, 0.0]]; // чужой голос и Анна
    w.ask("rec_start", json!([]));
    let r = w.ask("live_people", json!([]));
    let guest = r["rows"].as_array().unwrap().iter().find(|x| x["label"].as_str().unwrap().starts_with("Спикер")).unwrap()["id"].clone();
    let r = w.ask("live_rename", json!([guest, "Гость"]));
    assert!(labels(&r).contains(&"Гость"), "{r}");
    wait_for("звук пошёл в текст", || !w.fake.took("hear").is_empty());
    w.ask("rec_stop", json!([true]));
    let first = w.items()[0].clone();
    assert!(first["people"] == json!([]) && first["clusters"] == 2, "{first}"); // «Люди» не сужаются: имена – подсказками
    assert_eq!(first["expected"], json!(["Миша", "Анна", "Гость"]));
    assert_eq!(labels(&w.ask("live_people", json!([]))), Vec::<&str>::new()); // следующая запись – со своими участниками
    wait_for("конец", || !w.busy());
}

/// Раньше: текст на ходу включили посреди встречи, а число участников бралось из того, кого он успел услышать.
#[test]
fn participants_heard_only_partly_do_not_set_their_number() {
    let w = live("d-partly");
    w.ask("live_set", json!([false]));
    w.ask("rec_start", json!([]));
    std::thread::sleep(Duration::from_millis(3200)); // первые секунды встречи текст на ходу не слышал
    *w.fake.talk.lock().unwrap() = vec![vec![0.0, 1.0], vec![1.0, 0.0]];
    w.ask("live_set", json!([true]));
    w.ask("live_add", json!(["Анна"]));
    w.ask("rec_stop", json!([true]));
    assert_eq!(w.items()[0]["clusters"], -1);
    wait_for("конец", || !w.busy());
}

/// Раньше: панель участников открыли до записи – сохранённые за это время голоса в ней не появлялись.
#[test]
fn people_saved_after_the_panel_was_opened_are_recognized() {
    let w = live("d-refresh");
    w.ask("live_people", json!([]));
    places::write_bytes(&places::voices().join("Анна.npy"), &people::to_npy(&[vec![1.0, 0.0]])).unwrap();
    *w.fake.talk.lock().unwrap() = vec![vec![1.0, 0.0]];
    w.ask("rec_start", json!([]));
    assert!(labels(&w.ask("live_people", json!([]))).contains(&"Анна"));
    w.ask("rec_stop", json!([false]));
    wait_for("конец", || !w.busy());
}
