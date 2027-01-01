//! Что окно просит у программы: список, модели, люди, правки, готовые расшифровки.
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use crate::results::{self, Res, AUTO, DRAFT, PAGE, REVIEW, SPEAKERS, SRT, TEXT};
use crate::testing::{broken, have, home, locked, recording, wait_for, Window};
use crate::{asr, models, people, places};

/// Расшифровка одного человека name со словом word: 5 секунд речи.
fn transcript(name: &str, word: &str) -> Value {
    let end = word.chars().count() as f64 + 4.0;
    json!({"title": "а", "media": "а.m4a", "speakers": [{"name": name}], "turns": [{"spk": 0, "words": [{"w": format!(" {word}"), "s": 0.0, "e": end, "sure": true}]}]})
}

fn put(res: &Res, kind: &str, data: &Value) {
    results::write(&res.path(kind), &places::json_line(data)).unwrap();
}

fn get(res: &Res, kind: &str) -> Value {
    places::read_json(&res.path(kind)).unwrap().unwrap()
}

fn voice(name: &str, rows: &[[f32; 2]]) {
    let rows: Vec<Vec<f32>> = rows.iter().map(|r| r.to_vec()).collect();
    places::write_bytes(&places::voices().join(format!("{name}.npy")), &people::to_npy(&rows)).unwrap();
}

/// Сколько образцов голоса.
fn samples(name: &str) -> usize {
    people::load(&places::voices()).iter().find(|v| v.0 == name).map_or(0, |v| v.1.len())
}

/// Запись «а» с расшифровкой и открытой вкладкой правок -> (окно, id, результат, ключ вкладки).
fn opened(name: &str) -> (Window, String, Res, String) {
    let w = Window::new(name);
    let id = w.add("а.m4a");
    let res = w.res(&id);
    put(&res, AUTO, &transcript("Анна", "да"));
    let key = w.ask("review_open", json!([id, asr::TAG]))["id"].as_str().unwrap().to_string();
    (w, id, res, key)
}

fn applied(w: &Window) {
    wait_for("правки применятся", || w.events.of(&["review"]).iter().any(|e| !e["done"].is_null() || e["failed"] == true));
}

#[test]
fn a_transcript_is_given_as_text_and_the_way_of_copying_is_remembered() {
    let w = Window::new("a-copy");
    let id = w.add("а.m4a");
    assert!(w.ask("result_text", json!([id, asr::TAG]))["error"].as_str().unwrap().starts_with("Расшифровки нет"));
    results::write(&w.res(&id).path(SPEAKERS), &format!("# а.{}\n\n[00:00:01] Анна: да\n", asr::TAG)).unwrap();
    assert_eq!(w.ask("result_text", json!([id, asr::TAG])), json!({"text": "# а\n\n[00:00:01] Анна: да\n"}));
    let copy = || w.ask("settings", json!([]))["copy"].clone();
    assert_eq!(copy(), json!({"mode": "text", "prompt": ""}));
    w.ask("set_copy", json!([{"mode": "prompt"}]));
    w.ask("set_copy", json!([{"prompt": "Итоги"}]));
    w.ask("set_copy", json!([{"mode": "чужое"}]));
    assert_eq!(copy(), json!({"mode": "prompt", "prompt": "Итоги"}));
}

// ---------------------------------------------------------------- список

#[test]
fn a_recording_is_added_renamed_removed_and_brought_back() {
    let w = Window::new("a-list");
    let ids: Vec<String> = ["а.m4a", "б.m4a", "в.m4a"].iter().map(|n| w.add(n)).collect();
    assert_eq!(w.ask("rename", json!([ids[0], "а:б"])), json!({"error": "В имени файла нельзя \\ / : * ? \" < > |", "busy": false}));
    let new = w.dir.join("Планёрка").join("Планёрка.m4a");
    assert_eq!(w.ask("rename", json!([ids[0], "Планёрка"])), json!({"path": new}));
    assert!(new.exists() && w.dir.join("а.m4a").exists()); // копия в своей папке, сама запись не тронута
    let order = || w.items().iter().map(|i| i["id"].as_str().unwrap().to_string()).collect::<Vec<_>>();
    w.ask("remove", json!([ids[1]]));
    w.ask("remove", json!([ids[0]]));
    assert_eq!(order(), ids[2..]);
    assert_eq!((w.ask("restore", json!([ids[0]])), w.ask("restore", json!([ids[1]]))), (json!(""), json!("")));
    assert_eq!(order(), ids);
    assert_eq!(w.ask("restore", json!([ids[1]])), "Запись уже в очереди");
    w.ask("remove", json!([ids[2]]));
    w.api.add_paths(&[w.dir.join("в.m4a")]); // добавили снова сами
    assert_eq!((w.ask("restore", json!([ids[2]])), order().len()), (json!("Запись уже в очереди"), 3));
}

#[test]
fn what_cannot_be_added_is_said() {
    let w = Window::new("a-dropped");
    w.api.dropped(&[]);
    assert!(w.events.all()[0]["message"].as_str().unwrap().contains("из папки"));
    recording(&w.dir, "сп/а.m4a");
    recording(&w.dir, "сп/заметка.txt");
    assert_eq!(w.api.add_paths(&[w.dir.join("сп")]), json!({"added": 1, "message": ""})); // .txt внутри папки – не в счёт
    assert_eq!(w.api.add_paths(&[w.dir.join("сп/а.m4a")])["message"], "Файл уже добавлен в очередь");
    assert_eq!(w.api.add_paths(&[w.dir.join("нет.m4a")])["message"], "Не найден: нет.m4a");
}

// ---------------------------------------------------------------- модели и настройки

#[test]
fn settings_change_only_while_the_queue_is_idle() {
    let w = Window::new("a-options");
    w.add("а.m4a");
    assert_eq!(w.ask("set_options", json!([{"threads": 3, "evil": 1}])), "");
    let held = w.hold_run();
    for (name, args) in [("set_options", json!([{"threads": 5}])), ("choose_model", json!(["whisper-small"]))] {
        assert!(w.ask(name, args).as_str().unwrap().contains("остановите очередь"), "{name}");
    }
    assert!(w.ask("choose_dir", json!(["models"]))["error"].as_str().unwrap().contains("остановите очередь"));
    assert!(w.ask("delete_model", json!([models::ROLES]))["error"].as_str().unwrap().contains("остановите очередь"));
    assert!(w.ask("download_model", json!(["whisper-small"])).as_str().unwrap().contains("остановите очередь"));
    held.store(false, Ordering::Relaxed);
    wait_for("конец", || !w.busy());
    let s = w.ask("snapshot", json!([]));
    assert_eq!((&s["options"]["threads"], &s["model_key"]), (&json!(3), &json!(asr::TAG)));
}

#[test]
fn the_default_model_goes_to_new_and_idle_queues_only() {
    let w = Window::new("a-default");
    let model = |w: &Window| w.ask("snapshot", json!([]))["model_key"].as_str().unwrap().to_string();
    assert_eq!((model(&w), w.ask("settings", json!([]))["default_model"].clone()), (asr::TAG.into(), json!(asr::TAG)));
    let got = w.ask("set_default_model", json!(["whisper-medium"]));
    assert_eq!((got["default_model"].clone(), got["message"].clone(), model(&w)), (json!("whisper-medium"), json!(""), "whisper-medium".into()));
    assert_eq!(w.ask("set_default_model", json!(["нет такой"])), json!({"error": "Нет такой модели"}));
    // выбранное в прошлый раз при новом запуске не сбрасывается, а новая очередь – с моделью по умолчанию
    w.ask("choose_model", json!([asr::TAG]));
    let dir = w.dir.clone();
    assert_eq!(model(&Window::open(dir.clone())), asr::TAG);
    std::fs::remove_file(places::queue()).unwrap();
    assert_eq!(model(&Window::open(dir)), "whisper-medium");
    // запись ждёт продолжения прежней моделью – очередь не трогать, но сказать
    w.add("а.m4a");
    let api = w.api.clone();
    w.fake.on("text", move |i| { if i == "1" { api.call("stop_now", vec![]).unwrap(); } Ok(()) });
    w.run();
    assert_eq!(w.items()[0]["state"], "paused");
    assert!(w.ask("set_default_model", json!(["whisper-small"]))["message"].as_str().unwrap().contains("сейчас её менять нельзя"));
    assert_eq!(model(&w), asr::TAG);
}

#[test]
fn a_chosen_model_drops_the_language_it_does_not_know() {
    let w = Window::new("a-choose");
    let lang = || w.ask("snapshot", json!([]))["options"]["lang"].as_str().unwrap().to_string();
    for (model, set, left) in [("whisper-small", "ja", "ja"), ("gigaam-ml-v2", "", "auto"), ("gigaam-ml-v2", "kk", "kk"), (asr::TAG, "", "auto")] {
        assert_eq!(w.ask("choose_model", json!([model])), "");
        if !set.is_empty() {
            w.ask("set_options", json!([{"lang": set}]));
        }
        assert_eq!(lang(), left, "{model}");
    }
    assert_eq!(w.ask("choose_model", json!(["whisper-tiny"])), "Нет такой модели");
}

#[test]
fn look_is_saved_and_a_broken_value_falls_back() {
    let w = Window::new("a-look");
    assert_eq!(w.ask("settings", json!([]))["theme"], "auto");
    let dark = json!({"theme": "dark", "lang": "en", "calm": true, "glass": false});
    assert_eq!(w.ask("set_look", json!([dark])), dark);
    for bad in [json!({"theme": "pink"}), json!({"calm": 1}), json!({"glass": 0}), json!({"evil": 1})] {
        assert!(w.ask("set_look", json!([bad]))["error"].as_str().unwrap().contains("Неизвестная"));
    }
    places::save_settings(json!({"theme": "pink", "calm": "да"})).unwrap(); // руками в settings.json
    assert_eq!(places::look(), json!({"theme": "auto", "lang": "en", "calm": false, "glass": false}));
}

#[test]
fn english_program_names_people_in_english() {
    let w = Window::new("a-english");
    assert_eq!(crate::speakers::label(&[], 1), "Спикер 2");
    w.ask("set_look", json!([{"lang": "en"}]));
    assert!(crate::speakers::label(&[], 1) == "Speaker 2" && crate::speakers::generic("Speaker 2") && crate::speakers::generic("Спикер 2"));
}

#[test]
fn damaged_settings_are_told_about_and_do_not_ask_to_download() {
    let w = Window::new("a-broken-settings");
    results::write(&places::home().join("settings.json"), "{оборван").unwrap();
    let s = w.ask("snapshot", json!([]));
    assert!(s["missing"] == json!([]) && s["settings_error"].as_str().unwrap().contains("settings.json"));
    assert_eq!(w.ask("me", json!([])), json!({"name": "", "asked": true})); // с вопросом про имя не приставать
    *w.folder.lock().unwrap() = Some(w.dir.join("новые"));
    assert_eq!(w.ask("choose_dir", json!(["models"]))["models_dir"], json!(w.dir.join("новые"))); // выбор папки их чинит
    assert_eq!(w.ask("snapshot", json!([]))["settings_error"], "");
}

// ---------------------------------------------------------------- люди

#[test]
fn the_user_names_themselves() {
    let w = Window::new("a-me");
    let set = |args: Value| w.ask("set_me", args);
    assert_eq!(w.ask("me", json!([])), json!({"name": "", "asked": false})); // первый запуск: окно спросит
    assert_eq!((set(json!(["  "])), w.ask("me", json!([]))), (json!({"people": []}), json!({"name": "", "asked": true}))); // «Пропустить»
    voice("Анна", &[[1.0, 0.0], [0.0, 1.0]]);
    assert!(set(json!(["Миша/Михаил"]))["error"].as_str().unwrap().contains("нельзя"));
    assert_eq!(set(json!(["Анна"])), json!({"confirm": "Голос «Анна» уже сохранён. Это ваш голос?"})); // своего голоса ещё нет
    assert_eq!(set(json!(["Михаил"]))["people"], json!([{"name": "Михаил", "n": 0, "me": true}, {"name": "Анна", "n": 2, "me": false}]));
    voice("Михаил", &[[1.0, 0.0]]);
    let id = w.add("а.m4a");
    w.ask("add_person", json!([id, "Михаил"]));
    assert!(set(json!(["Анна"]))["error"].as_str().unwrap().contains("уже сохранён")); // с чужим голосом не смешивать
    assert_eq!(set(json!([""])), json!({"error": "Имя не может быть пустым"}));
    assert_eq!(set(json!(["Миша"]))["people"][0], json!({"name": "Миша", "n": 1, "me": true}));
    assert!((samples("Миша"), samples("Михаил")) == (1, 0) && w.items()[0]["people"] == json!(["Миша"]));
    assert_eq!(w.ask("delete_voice", json!(["Миша"]))[0], json!({"name": "Миша", "n": 0, "me": true})); // голоса нет, «Я» остался
    assert_eq!(w.items()[0]["people"], json!(["Миша"]));
    w.ask("add_person", json!([id, "Анна"]));
    w.ask("delete_voice", json!(["Анна"]));
    assert_eq!(w.items()[0]["people"], json!(["Миша"])); // удалённого человека в записи не ждут
    let held = w.hold_run();
    assert!(set(json!(["Михаил"]))["error"].as_str().unwrap().contains("остановите очередь"));
    voice("Анна", &[[1.0, 0.0]]);
    assert!(w.ask("delete_voice", json!(["Анна"]))["error"].as_str().unwrap().contains("остановите очередь") && samples("Анна") == 1); // запись в работе вернула бы голос
    held.store(false, Ordering::Relaxed);
    wait_for("конец", || !w.busy());
    assert_eq!(places::me(), "Миша");
}

#[test]
fn a_person_is_renamed_in_people_the_queue_and_ready_transcripts() {
    let (w, id, res, key) = opened("a-person");
    voice("Анна", &[[1.0, 0.0]]);
    voice("Борис", &[[0.0, 1.0]]);
    let other = Res::of(&places::recordings().unwrap().join("б/б.m4a"), asr::TAG); // не в очереди, но в папке записей
    put(&other, AUTO, &transcript("Борис", "нет"));
    w.ask("add_person", json!([id, "Анна"]));
    let usage = |n: &str| w.ask("person_usage", json!([n]))["files"].as_u64().unwrap();
    assert_eq!((usage("Анна"), usage("Борис"), usage("Вера")), (1, 1, 0));
    let rename = |args: Value| w.ask("rename_person", args);
    assert!(rename(json!(["Анна", "борис"]))["error"].as_str().unwrap().contains("уже есть")); // двух людей не смешивать
    assert!(rename(json!(["Анна", "Анна/К"]))["error"].as_str().unwrap().contains("нельзя"));
    let r = rename(json!(["Анна", "Анна К."])); // только в «Людях»
    assert!(r["changed"] == 0 && samples("Анна К.") == 1 && w.items()[0]["people"] == json!(["Анна К."]));
    assert_eq!((get(&res, AUTO)["speakers"][0]["name"].clone(), usage("Анна")), (json!("Анна"), 1)); // файлы не тронуты

    voice("Анна", &[[1.0, 0.0]]);
    assert!(rename(json!(["Анна", "Аня", true]))["error"].as_str().unwrap().contains("Закройте правки"));
    w.ask("review_close", json!([key]));
    put(&res, DRAFT, &transcript("Анна", "да"));
    results::write(&res.path(PAGE), "<html>").unwrap(); // страница правок прежних версий
    let r = rename(json!(["Анна", "Аня", true]));
    assert!(r["changed"] == 1 && r.get("error").is_none(), "{r}");
    for kind in [AUTO, DRAFT] { // и несохранённые правки
        assert_eq!(get(&res, kind)["speakers"][0]["name"], "Аня");
    }
    assert!(results::read_text(&res.path(SPEAKERS)).unwrap().contains("[00:00:00] Аня: да") && !res.path(PAGE).exists());
    assert_eq!((usage("Анна"), usage("Аня")), (0, 1));

    let busy = locked(&res.path(AUTO));
    let r = rename(json!(["Аня", "Яна", true]));
    assert!(r["error"].as_str().unwrap().contains("в 1 из 1"), "{r}"); // не поменялось – сказать, а не промолчать
    drop(busy);
}

#[test]
fn the_user_renamed_among_people_may_take_a_saved_voice() {
    let w = Window::new("a-me-person");
    w.ask("set_me", json!(["Миша"]));
    voice("Михаил", &[[1.0, 0.0]]);
    assert!(w.ask("rename_person", json!(["Миша", "Михаил"]))["confirm"].is_string());
    let r = w.ask("rename_person", json!(["Миша", "Михаил", false, true]));
    assert_eq!((r["people"].clone(), places::me()), (json!([{"name": "Михаил", "n": 1, "me": true}]), "Михаил".into()));
}

// ---------------------------------------------------------------- готовые расшифровки

#[test]
fn a_transcript_with_a_draft_of_edits_is_not_copied() {
    let (w, id, res, key) = opened("a-copy-draft");
    results::write(&res.path(SPEAKERS), "[00:00:00] Анна: да\n").unwrap();
    let copied = || w.ask("result_text", json!([id, asr::TAG]));
    assert_eq!(w.ask("review_draft", json!([key, transcript("Аня", "да").to_string()])), "");
    w.ask("review_close", json!([key]));
    assert!(copied()["error"].as_str().unwrap().starts_with("Сначала примените правки"));
    put(&res, AUTO, &transcript("Анна", "нет")); // распознали заново: черновик уже не к этой расшифровке
    assert_eq!(copied()["text"], "[00:00:00] Анна: да\n");
}

#[test]
fn ready_text_with_and_without_speakers() {
    let w = Window::new("a-lines");
    let id = w.add("а.m4a");
    let (res, lines) = (w.res(&id), || w.ask("result_lines", json!([id]))["lines"].clone());
    assert_eq!(lines(), json!([]));
    w.ask("set_options", json!([{"speakers": false}]));
    results::write(&res.path(TEXT), "[00:00:01] Привет: как дела\n").unwrap();
    assert_eq!(lines(), json!([{"start": 1, "who": "", "text": "Привет: как дела"}])); // без спикеров «Привет» – не имя
    results::write(&res.path(SPEAKERS), "# а\n\n- Анна: 00:00:05 речи\n\n[00:00:01] Анна: да: нет\n[01:02:03] Спикер 2: ок\n").unwrap();
    assert_eq!(lines(), json!([{"start": 1, "who": "Анна", "text": "да: нет"}, {"start": 3723, "who": "Спикер 2", "text": "ок"}]));
    // распознали заново без спикеров: прежний файл со спикерами остался, но читается новый текст
    let past = std::time::SystemTime::now() - std::time::Duration::from_secs(60);
    std::fs::File::options().write(true).open(res.path(SPEAKERS)).unwrap().set_modified(past).unwrap();
    assert_eq!(lines(), json!([{"start": 1, "who": "", "text": "Привет: как дела"}]));
    assert_eq!(w.ask("result_text", json!([id, asr::TAG])), json!({"text": "[00:00:01] Привет: как дела\n"}));
}

#[test]
fn one_transcript_is_deleted_and_the_others_stay() {
    let (w, id, one, key) = opened("a-delete");
    let two = Res::of(&one.folder.join("а.m4a"), "whisper-medium");
    for r in [&one, &two] {
        results::write(&r.path(TEXT), "да\n").unwrap();
        put(r, AUTO, &transcript("Анна", "да"));
    }
    results::write(&two.dir().join("мои заметки.txt"), "не программы").unwrap();
    let delete = |tag: &str| w.ask("delete_result", json!([id, tag])).as_str().unwrap().to_string();
    assert_eq!((w.items()[0]["state"].clone(), w.items()[0]["versions"].as_array().unwrap().len()), (json!("done"), 2));
    assert!(delete(asr::TAG).contains("Закройте правки"));
    w.ask("review_close", json!([key]));

    let kinds = [SPEAKERS, REVIEW, AUTO, TEXT, SRT];
    kinds.iter().filter(|k| !one.path(k).exists()).for_each(|k| results::write(&one.path(k), "{}\n").unwrap());
    let busy = locked(&one.path(SRT)); // один файл занят – расшифровка остаётся целой
    assert!(delete(asr::TAG).contains("Не удалось удалить") && kinds.iter().all(|k| one.path(k).exists()));
    drop(busy);
    assert_eq!(delete(asr::TAG), "");
    assert!(!one.dir().exists() && two.path(TEXT).exists());
    assert_eq!(delete("whisper-medium"), "");
    assert!(two.dir().join("мои заметки.txt").exists() && one.folder.join("а.m4a").exists());
    assert_eq!(w.items()[0]["state"], "queued");
}

// ---------------------------------------------------------------- вкладка «Правки»

#[test]
fn a_draft_belongs_to_the_transcript_it_was_made_for() {
    let (w, id, res, key) = opened("a-draft");
    let open = || w.ask("review_open", json!([id, asr::TAG]));
    assert_eq!((open()["data"].clone(), open()["draft"].clone()), (transcript("Анна", "да"), Value::Null));
    let mut edited = transcript("Аня", "да");
    edited["edits"] = json!(1);
    assert_eq!(w.ask("review_draft", json!([key, edited.to_string()])), "");
    let again = open();
    assert_eq!((again["data"].clone(), again["draft"]["speakers"][0]["name"].clone(), again["draft"]["edits"].clone()), (transcript("Анна", "да"), json!("Аня"), json!(1)));
    put(&res, AUTO, &transcript("Анна", "нет")); // распознали заново: слова другие
    assert_eq!(open()["draft"], Value::Null);
    w.ask("review_draft", json!([key, null]));
    assert!(!res.path(DRAFT).exists());
}

#[test]
fn edits_stay_with_the_model_they_were_opened_for() {
    let (w, id, one, key) = opened("a-two-models");
    let two = Res::of(&one.folder.join("а.m4a"), "whisper-medium");
    assert!(w.ask("review_open", json!([id, "whisper-medium"]))["error"].as_str().unwrap().contains("без спикеров"));
    put(&two, AUTO, &transcript("Анна", "нет"));
    w.ask("choose_model", json!(["whisper-medium"])); // модель сменили, пока правят
    w.ask("review_draft", json!([key, transcript("Аня", "да").to_string()]));
    assert!(one.path(DRAFT).exists() && !two.path(DRAFT).exists());
    let second = w.ask("review_open", json!([id, "whisper-medium"]));
    assert!(second["id"] != json!(key) && second["draft"].is_null());
    assert_eq!(w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]))["ok"], true);
    applied(&w);
    assert!(one.path(REVIEW).exists() && !one.path(DRAFT).exists() && !two.path(REVIEW).exists());
    assert!(w.ask("rename", json!([id, "новое"]))["error"].as_str().unwrap().contains("Закройте правки"));
}

#[test]
fn saved_edits_go_to_the_files_and_voices() {
    let (w, _, res, key) = opened("a-save");
    let save = |d: &Value| w.ask("review_save", json!([key, d.to_string()]));
    assert_eq!(save(&transcript("Аня", "да"))["ok"], true);
    applied(&w);
    assert!(w.said().starts_with("Сохранено и применено"), "{}", w.said());
    assert!(results::read_text(&res.path(SPEAKERS)).unwrap().contains("Аня: да") && samples("Аня") == 1);
    put(&res, AUTO, &transcript("Анна", "нет")); // распознали заново
    let got = save(&transcript("Аня", "да"));
    assert!(got["ok"] == false && got["text"].as_str().unwrap().contains("заново"));
    w.ask("review_close", json!([null]));
    assert_eq!(save(&transcript("Аня", "да")), json!({"ok": false, "text": "Правки закрыты"}));
}

/// Раньше: правки ждут конца очереди, а очередь за это время распознала ту же запись – старые правки ложились поверх новой.
#[test]
fn edits_wait_for_the_recording_in_work_and_look_again() {
    for (again, end) in [(false, "Сохранено и применено"), (true, "распознана заново")] {
        let (w, _, res, key) = opened(if again { "a-wait-again" } else { "a-wait" });
        results::write(&res.path(TEXT), "[00:00:00] да\n").unwrap(); // эта уже готова
        w.add("б.m4a");
        let held = w.hold_run();
        assert_eq!(w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]))["ok"], true);
        wait_for("правки ждут", || w.said().contains("запись в работе"));
        assert!(!res.path(SPEAKERS).exists());
        if again {
            put(&res, AUTO, &transcript("Анна", "другое"));
        }
        held.store(false, Ordering::Relaxed);
        wait_for(end, || w.said().contains(end));
        assert_eq!(res.path(SPEAKERS).exists(), !again);
        assert_eq!(w.events.of(&["review"]).iter().any(|e| e["failed"] == true), again); // и вкладка правок узнаёт, что они не действуют
    }
}

/// Раньше: запись убрали из списка, пока её правки ждали очереди, – правки молча пропадали.
#[test]
fn edits_of_a_recording_removed_from_the_list_are_still_applied() {
    let (w, id, res, key) = opened("a-gone");
    results::write(&res.path(TEXT), "[00:00:00] да\n").unwrap();
    w.add("б.m4a");
    let held = w.hold_run();
    w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]));
    wait_for("правки ждут", || w.said().contains("запись в работе"));
    w.ask("review_close", json!([key]));
    w.ask("remove", json!([id]));
    held.store(false, Ordering::Relaxed);
    applied(&w);
    assert!(w.said().contains("Сохранено и применено") && res.path(SPEAKERS).exists() && samples("Аня") == 1, "{}", w.said());
}

/// Раньше: голос не записался (файл испорчен, диск полон), а окно говорило только «Сохранено и применено».
#[test]
fn a_voice_that_was_not_saved_is_told_about() {
    let (w, _, _, key) = opened("a-bad-voice");
    places::write_bytes(&places::voices().join("Аня.npy"), b"junk").unwrap();
    w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]));
    applied(&w);
    let last = w.said();
    assert!(last.contains("Сохранено и применено") && last.contains("Аня: голос не записан") && last.contains("Удалите этот голос"), "{last}");
}

/// Раньше: переименование посреди «Применить» – правки писались в прежнюю папку и пропадали.
#[test]
fn a_recording_is_not_renamed_while_its_edits_are_applied() {
    let (w, id, _, key) = opened("a-rename-apply");
    let held = Arc::new(AtomicBool::new(true));
    let h = held.clone();
    w.fake.on("prints", move |_| { wait_for("отпустят", || !h.load(Ordering::Relaxed)); Ok(()) });
    w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]));
    w.ask("review_close", json!([key]));
    let r = w.ask("rename", json!([id, "новое"]));
    assert!(r["busy"] == true && r["error"].as_str().unwrap().contains("применяются"), "{r}");
    assert_eq!(w.ask("result_text", json!([id, asr::TAG])), json!({"error": "Правки ещё применяются, скопируйте чуть позже"})); // вкладка уже закрыта
    // закрытие окна дожидается правок: голоса не остаются записанными наполовину
    let t = places::spawn({ let api = w.api.clone(); move || api.close() });
    std::thread::sleep(std::time::Duration::from_millis(100));
    assert!(!t.is_finished() && samples("Аня") == 0);
    held.store(false, Ordering::Relaxed);
    t.join().unwrap();
    assert_eq!(samples("Аня"), 1);
    assert!(w.ask("rename", json!([id, "новое"]))["path"].is_string());
}

/// Раньше: без моделей разметки «Применить» говорило «не применились», хотя правки уже лежали в файлах.
#[test]
fn edits_are_applied_even_when_voices_cannot_be_learned() {
    let (w, _, res, key) = opened("a-no-roles");
    models::paths(models::ROLES, &places::models().unwrap()).iter().for_each(|p| std::fs::remove_file(p).unwrap());
    w.ask("review_save", json!([key, transcript("Аня", "да").to_string()]));
    applied(&w);
    assert!(w.said().starts_with("Сохранено и применено") && w.said().contains("Голоса не пополнены: не скачаны модели"), "{}", w.said());
    have(&[models::ROLES]);
    w.fake.on("sound", |_| broken("звук не читается"));
    w.events.clear();
    w.ask("review_save", json!([key, transcript("Яна", "да").to_string()]));
    applied(&w);
    assert!(w.said().contains("звук не читается") && results::read_text(&res.path(SPEAKERS)).unwrap().contains("Яна: да"), "{}", w.said());
}

#[test]
fn a_file_open_elsewhere_brings_the_edits_back() {
    let (w, id, res, key) = opened("a-busy-file");
    results::write(&res.path(SPEAKERS), "было").unwrap();
    let busy = locked(&res.path(SPEAKERS));
    let mut edited = transcript("Аня", "да");
    edited["edits"] = json!(3);
    assert_eq!(w.ask("review_save", json!([key, edited.to_string()]))["ok"], true);
    applied(&w);
    drop(busy);
    assert!(w.events.of(&["review"]).last().unwrap()["failed"] == true && w.said().contains("открыт в другой программе") && !w.said().contains("os error"), "{}", w.said());
    assert_eq!(results::read_text(&res.path(SPEAKERS)).unwrap(), "было");
    let again = w.ask("review_open", json!([id, asr::TAG])); // открыли снова – правки на месте
    assert_eq!((again["draft"]["speakers"][0]["name"].clone(), again["draft"]["edits"].clone()), (json!("Аня"), json!(3)));
}

#[test]
fn an_unlike_voice_under_a_known_name_is_asked_about() {
    let (w, _, res, key) = opened("a-unlike");
    voice("Анна", &[[1.0, 0.0]]);
    *w.fake.print.lock().unwrap() = vec![0.0, 1.0]; // «Анна» звучит иначе
    let answer = |a: Value| w.ask("review_namesakes", json!([key, a]));
    let asked = || w.events.of(&["review"]).iter().find(|e| e["askNamesakes"].is_array()).map(|e| e["askNamesakes"].clone());
    w.ask("review_save", json!([key, transcript("Анна", "да").to_string()]));
    wait_for("спросят, кто это", || asked().is_some());
    assert_eq!((asked().unwrap(), samples("Анна")), (json!([{"name": "Анна", "score": 0.0}]), 1)); // ничего, пока не ответят
    for bad in ["Анна", "Анна/К"] {
        assert_eq!(answer(json!({"Анна": bad}))["ok"], false, "{bad}");
    }
    w.events.clear();
    assert_eq!(answer(json!({"Анна": ""}))["ok"], true); // тот же человек
    applied(&w);
    assert_eq!(samples("Анна"), 2);
    w.events.clear();
    assert_eq!(answer(json!({"Анна": "Анна К."}))["ok"], true); // другой: в правках – новое имя
    applied(&w);
    assert_eq!((samples("Анна"), samples("Анна К."), get(&res, REVIEW)["speakers"][0]["name"].clone()), (2, 1, json!("Анна К.")));
}

/// Раньше имена менялись по одному, и обмен сливал двоих в одного.
#[test]
fn two_people_can_swap_names() {
    let (w, _, res, key) = opened("a-swap");
    let mut said = transcript("Анна", "да");
    said["speakers"] = json!([{"name": "Анна"}, {"name": "Борис"}]);
    w.ask("review_save", json!([key, said.to_string()]));
    applied(&w);
    w.events.clear();
    assert_eq!(w.ask("review_namesakes", json!([key, {"Анна": "Борис", "Борис": "Анна"}]))["ok"], true);
    applied(&w);
    let names = get(&res, REVIEW)["speakers"].clone();
    assert_eq!((&names[0]["name"], &names[1]["name"]), (&json!("Борис"), &json!("Анна")));
}

/// Раньше: по короткому образцу голос перезаписывался, если прежний файл не прочитался.
#[test]
fn an_unreadable_voice_is_not_overwritten_and_can_be_deleted() {
    let (w, _, _, key) = opened("a-broken-voice");
    let p: PathBuf = places::voices().join("Анна.npy");
    results::write(&p, "не голос").unwrap();
    w.ask("review_save", json!([key, transcript("Анна", "да").to_string()]));
    applied(&w);
    assert_eq!(std::fs::read(&p).unwrap(), "не голос".as_bytes());
    assert_eq!(w.ask("people", json!([])), json!([{"name": "Анна", "n": 0, "me": false}]));
    assert_eq!(w.ask("delete_voice", json!(["Анна"])), json!([]));
}

#[test]
fn an_unknown_method_and_a_lost_page_are_errors() {
    let w = Window::new("a-unknown");
    assert!(w.api.call("нет такого", vec![]).is_err() && w.api.call("move", vec![json!("x")]).is_err());
    assert!(home("a-nothing").exists()); // папка теста заводится сама
}

/// Волна плеера считается один раз на запись и лежит рядом с ней; после распознавания она уже готова.
#[test]
fn the_wave_of_the_player_is_made_once() {
    let w = Window::new("a-wave");
    let id = w.add("а.m4a");
    let rec = PathBuf::from(w.items()[0]["path"].as_str().unwrap());
    let file = results::recording_file(&rec, results::WAVE);
    assert_eq!((w.ask("wave", json!([id])), w.ask("wave", json!([id])), w.fake.took("wave")), (json!("0z"), json!("0z"), vec!["а".to_string()]));
    let later = std::time::SystemTime::now() + Duration::from_secs(60);
    std::fs::File::options().write(true).open(&rec).unwrap().set_modified(later).unwrap(); // запись подменили
    assert_eq!((w.ask("wave", json!([id])), w.fake.took("wave").len()), (json!("0z"), 1));
    std::fs::File::options().write(true).open(&rec).unwrap().set_modified(std::time::SystemTime::now() - Duration::from_secs(60)).unwrap();
    std::fs::remove_file(&file).unwrap();
    w.ask("start", json!([]));
    wait_for("конец", || !w.busy());
    assert_eq!((w.ask("wave", json!([id])).as_str().unwrap().len(), w.fake.took("wave").len()), (400, 0));
    std::fs::remove_file(&file).unwrap();
    w.fake.on("wave", |_| broken("не звук"));
    assert_eq!((w.ask("wave", json!([id])), file.exists(), w.ask("wave", json!(["нет"]))), (json!(""), false, json!("")));
}

/// Пока считается волна, ffmpeg держит файл: переименование его не ждёт, а волна считается заново – уже под новым именем.
#[test]
fn renaming_does_not_wait_for_the_wave() {
    let w = Arc::new(Window::new("a-wave-rename"));
    let id = w.add("а.m4a");
    let (at, go) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
    let (a, g) = (at.clone(), go.clone());
    w.fake.on("wave", move |_| { a.store(true, Ordering::Relaxed); wait_for("отпустят", || g.load(Ordering::Relaxed)); Ok(()) });
    let wave = places::spawn({ let (w, id) = (w.clone(), id.clone()); move || w.ask("wave", json!([id])) });
    wait_for("считается", || at.load(Ordering::Relaxed));
    let rename = places::spawn({ let (w, id) = (w.clone(), id.clone()); move || w.ask("rename", json!([id, "б"])) });
    std::thread::sleep(Duration::from_millis(100));
    go.store(true, Ordering::Relaxed);
    assert!(rename.join().unwrap()["error"].is_null());
    assert_eq!((wave.join().unwrap(), w.fake.took("wave")), (json!("0z"), vec!["а".to_string(), "б".into()]));
    let rec = PathBuf::from(w.items()[0]["path"].as_str().unwrap());
    assert!(results::recording_file(&rec, results::WAVE).exists() && results::stem(&rec) == "б");
}

/// То же с именем, отложенным до конца распознавания.
#[test]
fn a_postponed_name_does_not_meet_the_wave() {
    let w = Arc::new(Window::new("a-wave-later"));
    let id = w.add("а.m4a");
    let [text, text_go, wave, wave_go] = [(); 4].map(|_| Arc::new(AtomicBool::new(false)));
    let step = |at: &Arc<AtomicBool>, go: &Arc<AtomicBool>| { let (a, g) = (at.clone(), go.clone()); move |_: &str| { a.store(true, Ordering::Relaxed); wait_for("отпустят", || g.load(Ordering::Relaxed)); Ok(()) } };
    w.fake.on("sound", step(&text, &text_go));
    w.fake.on("wave", step(&wave, &wave_go));
    w.ask("start", json!([]));
    wait_for("распознаётся", || text.load(Ordering::Relaxed));
    assert_eq!(w.ask("rename", json!([id, "б"])), json!({"pending": "б"}));
    let made = places::spawn({ let (w, id) = (w.clone(), id.clone()); move || w.ask("wave", json!([id])) });
    wait_for("считается", || wave.load(Ordering::Relaxed));
    text_go.store(true, Ordering::Relaxed);
    wait_for("распозналось", || !w.events.of(&["done"]).is_empty());
    std::thread::sleep(Duration::from_millis(50));
    assert_eq!(results::stem(&PathBuf::from(w.items()[0]["path"].as_str().unwrap())), "а"); // волна ещё держит файл
    wave_go.store(true, Ordering::Relaxed);
    wait_for("конец", || !w.busy());
    assert_eq!(made.join().unwrap().as_str().unwrap().len(), 400); // своё бросила: рисунок уже посчитан при распознавании
    assert_eq!(results::stem(&PathBuf::from(w.items()[0]["path"].as_str().unwrap())), "б");
}
