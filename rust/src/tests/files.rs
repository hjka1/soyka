//! Настройки, голоса, расшифровки, журналы, переименование и плеер: что лежит на диске и что с ним бывает
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{json, Value};

use crate::player::Player;
use crate::rename::rename;
use crate::results::{self, Res, AUTO, PAGE, PARTIAL, REVIEW, SPEAKERS, TEXT};
use crate::testing::{folder, home, locked};
use crate::{asr, audio, estimate, people, places, transcript};

// ---------------------------------------------------------------- настройки

#[test]
fn folders_come_from_settings() {
    let d = home("f-places");
    let data = places::home();
    assert_eq!((places::models().unwrap(), places::voices(), places::queue()), (data.join("models"), data.join("voices"), data.join("queue.json")));
    let set = |v: Value| { places::save_settings(json!({"models_dir": v})).unwrap(); places::models().unwrap() };
    assert_eq!(set(json!(d.join("большой диск"))), d.join("большой диск"));
    assert_eq!(set(json!("общие/модели")), data.join("общие/модели")); // без диска – от папки данных
    if cfg!(windows) {
        assert_eq!(set(json!("/модели")), data.join("модели")); // а не от корня диска
        assert_eq!(set(json!("C:/программа/../модели")).to_str(), Some(r"C:\модели")); // иначе Проводник откроет «Документы»
    }
    assert_eq!((set(Value::Null), places::settings().unwrap().len()), (data.join("models"), 0));
}

/// Имя папки английское, но записи, сделанные до 0.4.0, остаются на месте.
#[test]
fn recordings_folder_is_english_unless_the_old_one_is_there() {
    home("f-recordings");
    let documents = places::home().join("user").join("Documents");
    let now = || places::recordings().unwrap();
    assert_eq!(now(), documents.join("Soyka Recordings"));
    std::fs::create_dir_all(documents.join("Записи Soyka")).unwrap();
    assert_eq!(now(), documents.join("Записи Soyka"));
    std::fs::create_dir_all(documents.join("Soyka Recordings")).unwrap();
    assert_eq!(now(), documents.join("Записи Soyka")); // есть обе – с прежней, где записи уже лежат
    places::save_settings(json!({"recordings_dir": documents.join("мои")})).unwrap();
    assert_eq!(now(), documents.join("мои"));
}

/// Раньше: settings.json с меткой Блокнота не читался, а сохранение поверх испорченного стирало всё остальное.
#[test]
fn damaged_settings_are_kept_aside_and_the_rest_survives() {
    home("f-settings");
    let p = places::home().join("settings.json");
    let copies = || std::fs::read_dir(places::home()).unwrap().filter(|e| e.as_ref().unwrap().file_name().to_string_lossy().contains("испорчен")).count();
    results::write(&p, "\u{feff}{\"me\": \"Анна\", \"lang\": \"en\"}").unwrap(); // правили Блокнотом
    assert!(places::me() == "Анна" && copies() == 0);
    results::write(&p, r#"{"models_dir": 5, "me": "Анна", "lang": "en"}"#).unwrap();
    let e = places::models().unwrap_err().to_string();
    assert!(e.contains("settings.json") && e.contains("удалите"), "{e}");
    places::save_settings(json!({"theme": "dark"})).unwrap();
    assert_eq!((Value::Object(places::settings().unwrap()), copies()), (json!({"me": "Анна", "lang": "en", "theme": "dark"}), 1));
}

#[test]
#[cfg(windows)]
fn settings_that_cannot_be_read_now_are_not_replaced() {
    home("f-settings-busy");
    places::save_settings(json!({"me": "Анна"})).unwrap();
    let p = places::home().join("settings.json");
    let mut o = std::fs::OpenOptions::new();
    let busy = std::os::windows::fs::OpenOptionsExt::share_mode(&mut o, 0).read(true).open(&p).unwrap(); // не даёт и читать
    assert!(places::save_settings(json!({"lang": "en"})).is_err());
    drop(busy);
    assert_eq!(places::me(), "Анна");
}

#[test]
fn saving_from_several_threads_keeps_every_setting() {
    home("f-settings-threads");
    places::save_settings(json!({"models_dir": "D:/m", "me": "Анна"})).unwrap();
    let all: Vec<_> = (0..8).map(|k| places::spawn(move || (0..5).for_each(|_| places::save_settings(json!({format!("k{k}"): k})).unwrap()))).collect();
    all.into_iter().for_each(|t| t.join().unwrap());
    assert!(places::settings().unwrap().len() == 10 && places::me() == "Анна" && !places::home().join("settings.json.tmp").exists());
}

/// Раньше: вторая копия программы писала ту же очередь и настройки поверх первой.
#[test]
#[cfg(windows)]
fn only_one_program_works_with_the_data() {
    home("f-claim");
    let mut first = places::claim().unwrap().unwrap();
    assert!(places::claim().unwrap().is_none() && places::claimed_by().is_none()); // окна ещё нет
    first.window(77);
    assert!(places::claim().unwrap().is_none());
    assert_eq!(places::claimed_by(), Some((std::process::id(), 77)));
    drop(first); // закрылась или упала
    assert!(places::claim().unwrap().is_some() && places::claimed_by().is_none());
}

// ---------------------------------------------------------------- голоса

#[test]
fn a_voice_learns_only_what_is_similar_and_new() {
    home("f-voices");
    let learn = |name: &str, e: [f32; 4], trust: bool| people::learn(name, &e, trust);
    let said = |r: Result<String, String>| r.unwrap();
    let (a, far) = ([1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]);
    for bad in ["CON", "Отдел/Анна"] {
        assert!(learn(bad, a, false).unwrap_err().starts_with("голос не записан"));
    }
    assert!(!places::voices().exists());
    assert_eq!(said(learn("Миша", a, false)), "новый голос");
    assert_eq!(said(learn("миша", a, false)), "такой образец уже есть"); // то же имя
    assert_eq!(said(learn("Миша", [0.9, 0.43, 0.0, 0.0], false)), "добавлен образец (сходство 0.90), образцов 2");
    assert!(said(learn("Миша", far, false)).starts_with("не похож") && said(learn("Миша", far, true)).starts_with("добавлен"));
    let me = |k: usize| { let mut e = [0.0; 4]; (e[3], e[0]) = (1.0, k as f32); e };
    (1..12).for_each(|k| { learn("Миша", me(k), true).unwrap(); });
    assert!(people::load(&places::voices())[0].1.len() <= 8); // старые вытесняются
}

#[test]
fn a_broken_voice_does_not_hide_the_others() {
    home("f-broken-voice");
    places::write_bytes(&places::voices().join("Борис.npy"), &people::to_npy(&vec![vec![1.0; 4]; 2])).unwrap();
    results::write(&places::voices().join("Битый.npy"), "ой").unwrap();
    assert_eq!(people::load(&places::voices()).iter().map(|v| v.0.as_str()).collect::<Vec<_>>(), ["Борис"]);
    assert_eq!(people::rows("Миша"), json!([{"name": "Миша", "n": 0, "me": true}, {"name": "Битый", "n": 0, "me": false}, {"name": "Борис", "n": 2, "me": false}]));
    results::write(&places::home().join("чужое.npy"), "нужное").unwrap();
    assert!(!people::delete("../чужое") && places::home().join("чужое.npy").exists());
    assert!(people::delete("Битый") && !people::delete("Битый"));
}

// ---------------------------------------------------------------- расшифровки и журналы

fn touch(p: &Path, t: SystemTime) {
    std::fs::OpenOptions::new().write(true).open(p).unwrap().set_modified(t).unwrap();
}

#[test]
fn old_edits_without_a_mark_hold_by_the_time_of_the_file() {
    let res = Res::of(&folder("f-old-edits").join("а/а.m4a"), asr::TAG);
    assert!(transcript::current(&res).is_none());
    let data = |name: &str, s: f64| json!({"title": "а", "speakers": [{"name": name}], "turns": [{"spk": 0, "words": [{"w": " да", "s": s, "e": s + 0.5}]}]});
    results::write(&res.path(AUTO), &data("Анна", 0.0).to_string()).unwrap();
    results::write(&res.path(REVIEW), &data("Анна", 1.0).to_string()).unwrap();
    let t = res.path(AUTO).metadata().unwrap().modified().unwrap();
    let old = t - Duration::from_secs(100);
    touch(&res.path(REVIEW), old);
    assert_eq!(transcript::current(&res).unwrap(), data("Анна", 0.0)); // старше автоматической – не действуют
    transcript::rename_speakers(&res.path(REVIEW), &[("Анна", "Аня")]).unwrap();
    assert_eq!(res.path(REVIEW).metadata().unwrap().modified().unwrap(), old); // переименование не делает их новее
    touch(&res.path(REVIEW), t + Duration::from_secs(100));
    assert_eq!(transcript::current(&res).unwrap(), data("Аня", 1.0));
}

#[test]
fn days_are_counted_from_both_logs_once() {
    home("f-totals");
    assert_eq!(estimate::by_day(), json!({}));
    let runs = "{\"date\": \"2026-12-05T08:00:00\", \"audio_sec\": 100}\n{\"date\": \"2026-12-05T09:00:00\", \"audio_sec\": 20.5}\n{\"date\": \"2026-12-16T10:00:01\", \"audio_sec\": 60}\nбитая строка\n";
    results::write(&places::runs(), runs).unwrap();
    assert_eq!(estimate::by_day(), json!({"2026-12-05": 120.5, "2026-12-16": 60.0}));
    results::write(&places::recognized(), "{\"date\": \"2026-12-16T10:00:00\", \"sec\": 60}\n").unwrap();
    estimate::add_total(61.26);
    let today = chrono::Local::now().format("%Y-%m-%d").to_string();
    let days = estimate::by_day();
    assert!(days["2026-12-05"] == 120.5 && days[&today].as_f64().unwrap() >= 61.3 - 1e-9, "{days}");
}

// ---------------------------------------------------------------- переименование записи

const TAGS: [&str; 2] = [asr::TAG, "whisper-medium"];

/// встреча\встреча.m4a с результатами двух моделей, местом остановки третьей и своими файлами; рядом – встреча.v2.
fn meeting(name: &str) -> (PathBuf, PathBuf) {
    let d = folder(name);
    let rec = d.join("встреча").join("встреча.m4a");
    let put = |p: PathBuf, t: &str| results::write(&p, t).unwrap();
    put(rec.clone(), "звук");
    for tag in TAGS {
        let r = Res::of(&rec, tag);
        put(r.path(TEXT), "[00:00:00] Раз.\n");
        put(r.path(SPEAKERS), &format!("# {}\n\n[00:00:00] Анна: Раз.\n", r.base()));
        put(r.path(AUTO), &json!({"title": r.base(), "media": "встреча.m4a", "stem": r.base(), "turns": []}).to_string());
        put(r.path(PAGE), "страница прежних версий: встреча.m4a");
    }
    put(Res::of(&rec, "whisper-small").path(PARTIAL), r#"{"media": "встреча.m4a", "next": 1}"#);
    for kind in results::RECORDING_FILES {
        put(results::recording_file(&rec, kind), "{}");
    }
    put(d.join("встреча.v2/встреча.v2.m4a"), "другая");
    put(Res::of(&d.join("встреча.v2/встреча.v2.m4a"), asr::TAG).path(TEXT), "чужое");
    (d, rec)
}

/// Все файлы: путь -> (содержимое, время).
fn files(d: &Path) -> BTreeMap<String, (Vec<u8>, SystemTime)> {
    let mut out = BTreeMap::new();
    let mut dirs = vec![d.to_path_buf()];
    while let Some(dir) = dirs.pop() {
        for e in std::fs::read_dir(dir).unwrap().map(|e| e.unwrap().path()) {
            if e.is_dir() {
                dirs.push(e);
            } else {
                let name = e.strip_prefix(d).unwrap().to_string_lossy().replace('\\', "/");
                out.insert(name, (std::fs::read(&e).unwrap(), e.metadata().unwrap().modified().unwrap()));
            }
        }
    }
    out
}

#[test]
fn everything_of_the_recording_gets_the_new_name() {
    let (d, rec) = meeting("f-rename");
    let auto = Res::of(&rec, "whisper-medium").path(AUTO);
    let long_ago = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
    touch(&auto, long_ago);
    let new = rename(&rec, "Планёрка 05.12").unwrap();
    assert_eq!(new, d.join("Планёрка 05.12").join("Планёрка 05.12.m4a"));
    let all = files(&d);
    assert!(!d.join("встреча").exists() && all.keys().all(|f| f.starts_with("встреча.v2/") || !f.contains("встреча")), "{:?}", all.keys());
    assert!(results::RECORDING_FILES.iter().all(|k| results::recording_file(&new, k).exists()));
    let auto = Res::of(&new, "whisper-medium").path(AUTO);
    assert_eq!(auto.metadata().unwrap().modified().unwrap(), long_ago); // по нему решается, действуют ли правки прежних версий
    let read = |p: PathBuf| places::read_json(&p).unwrap().unwrap();
    assert_eq!(read(auto), json!({"title": "Планёрка 05.12.whisper-medium", "media": "Планёрка 05.12.m4a", "stem": "Планёрка 05.12.whisper-medium", "turns": []}));
    assert_eq!(read(Res::of(&new, "whisper-small").path(PARTIAL)), json!({"media": "Планёрка 05.12.m4a", "next": 1}));
    assert!(results::read_text(&Res::of(&new, asr::TAG).path(PAGE)).unwrap().contains("встреча.m4a")); // страница – как есть
}

/// Не записалось новое содержимое: имена, содержимое и время файлов – прежние.
#[test]
fn a_failure_at_any_step_puts_everything_back() {
    let (d, rec) = meeting("f-rollback");
    let r = Res::of(&rec, "whisper-medium");
    // здесь понадобится временный файл, а на его месте папка
    std::fs::create_dir(places::with_suffix(&Res { stem: "Планёрка".into(), ..r.clone() }.path(SPEAKERS), ".tmp")).unwrap();
    let before = files(&d);
    let e = rename(&rec, "Планёрка").unwrap_err();
    assert!(e.text.contains("ничего не переименовано"), "{e:?}");
    assert_eq!(files(&d), before);
    let busy = locked(&rec);
    let e = rename(&rec, "Планёрка").unwrap_err();
    assert!(e.busy && e.text.contains("открыт в другой программе") && files(&d) == before, "{e:?}");
    drop(busy);
}

/// Раньше: файл в папке открыт – Windows отвечает «нет доступа», и окно советовало искать права, а не закрыть программу.
#[test]
#[cfg(windows)]
fn an_open_folder_is_called_busy() {
    let (d, rec) = meeting("f-open-folder");
    results::write(&rec.with_file_name("заметки.txt"), "мои").unwrap();
    let (before, busy) = (files(&d), locked(&rec.with_file_name("заметки.txt")));
    let e = rename(&rec, "Планёрка").unwrap_err();
    assert!(e.busy && e.text.contains("Папка «встреча» или файл в ней открыты"), "{e:?}");
    drop(busy);
    assert_eq!(files(&d), before);
}

#[test]
fn names_that_would_mix_recordings_up_are_refused() {
    let (d, rec) = meeting("f-taken");
    let refused = |name: &str, why: &str| {
        let before = files(&d);
        let e = rename(&rec, name).unwrap_err();
        assert!(!e.busy && e.text.contains(why) && files(&d) == before, "{name}: {e:?}");
    };
    results::write(&d.join("Занято/заметки.txt"), "x").unwrap();
    refused("Занято.m4a", "уже есть папка");
    for (bad, why) in [("  ", "пустым"), ("a:b", "нельзя"), ("итог.", "точкой"), ("lpt1.m4a", "устройства"), ("CONOUT$", "устройства")] {
        refused(bad, why);
    }
    refused(&"я".repeat(199), "длинное");
    results::write(&rec.with_file_name("Планёрка.wav"), "x").unwrap();
    refused("Планёрка", "Планёрка.wav");
    results::write(&rec.with_file_name("встреча.wav"), "x").unwrap(); // чьи результаты – не понять
    refused("Другое", "встреча.wav");
    assert!(rename(&d.join("нет.m4a"), "x").unwrap_err().text.contains("не найден"));
}

#[test]
fn a_recording_outside_its_folder_takes_only_its_own() {
    let d = folder("f-outside");
    let rec = d.join("встреча.m4a");
    results::write(&rec, "x").unwrap();
    results::write(&Res::of(&rec, asr::TAG).path(TEXT), "текст").unwrap();
    let new = rename(&rec, "Планёрка").unwrap();
    assert_eq!(files(&d).keys().collect::<Vec<_>>(), [&format!("{}/Планёрка – text.txt", asr::TAG), "Планёрка.m4a"]);
    results::write(&d.join("Планёрка.wav"), "x").unwrap(); // рядом запись с тем же именем: результаты остаются на месте
    rename(&new, "Итог").unwrap();
    assert!(d.join("Итог.m4a").exists() && Res::of(&new, asr::TAG).path(TEXT).exists());
}

/// Копию переименовали в окне – исходный файл, добавленный снова, второй копии не заводит.
#[test]
fn a_renamed_copy_is_still_the_same_recording() {
    let src = folder("f-copy").join("встреча.m4a");
    results::write(&src, "звук").unwrap();
    let new = rename(&results::place(&src).unwrap(), "Планёрка").unwrap();
    assert_eq!(results::place(&src).unwrap(), new);
    assert!(!src.with_file_name("встреча").exists());
}

#[test]
fn a_result_in_another_encoding_is_moved_as_is() {
    let (_, rec) = meeting("f-cp1251");
    let bytes = b"# \xe2\xf1\xf2\xf0\xe5\xf7\xe0"; // cp1251
    std::fs::write(Res::of(&rec, asr::TAG).path(SPEAKERS), bytes).unwrap();
    let new = rename(&rec, "Планёрка").unwrap();
    assert_eq!(std::fs::read(Res::of(&new, asr::TAG).path(SPEAKERS)).unwrap(), bytes);
}

// ---------------------------------------------------------------- звук: плеер и ffmpeg

fn get(url: &str) -> Vec<u8> {
    let (host, path) = url.strip_prefix("http://").unwrap().split_once('/').unwrap();
    let mut s = std::net::TcpStream::connect(host).unwrap();
    write!(s, "GET /{path} HTTP/1.1\r\n\r\n").unwrap();
    let mut out = vec![];
    s.read_to_end(&mut out).unwrap();
    let at = out.windows(4).position(|w| w == b"\r\n\r\n").unwrap() + 4;
    out.split_off(at)
}

/// ffmpeg есть не на каждой машине, где идут тесты; без него проверять нечего.
fn no_ffmpeg() -> bool {
    let missing = std::process::Command::new("ffmpeg").arg("-version").output().is_err();
    if missing {
        eprintln!("нет ffmpeg: проверка пропущена");
    }
    missing
}

/// 2 секунды тона.
fn tone(p: &Path, hz: f32) {
    let spec = hound::WavSpec { channels: 1, sample_rate: 48000, bits_per_sample: 16, sample_format: hound::SampleFormat::Int };
    let mut w = hound::WavWriter::create(p, spec).unwrap();
    (0..96000).for_each(|i| w.write_sample((9000.0 * (i as f32 * hz * std::f32::consts::TAU / 48000.0).sin()) as i16).unwrap());
    w.finalize().unwrap();
}

#[test]
fn the_wave_shows_loudness_and_pauses() {
    let sound = |parts: &[(usize, f32)]| -> Vec<f32> { // (кусочков по 25 мс, сила)
        parts.iter().flat_map(|&(n, a)| (0..n * 400).map(move |i| a * (i as f32 * 0.3).sin())).collect()
    };
    let w = audio::shape(&sound(&[(80, 0.5), (80, 0.0), (80, 0.05), (80, 0.5)]));
    assert_eq!((w.len(), &w[..80], &w[80..160], &w[240..]), (320, &*"z".repeat(80), &*"0".repeat(80), &*"z".repeat(80)));
    assert!(w[160..240].bytes().all(|b| (b'i'..=b'k').contains(&b)), "{w}"); // в 10 раз тише – посередине
    let long: Vec<_> = (0..4000).flat_map(|i| if i < 2000 { [(1, 0.5), (1, 0.0)] } else { [(1, 0.5), (1, 0.5)] }).collect();
    let w = audio::shape(&sound(&long)); // длинная: столбик – часть времени, когда говорили
    assert_eq!((w.len(), &w[..200], &w[200..]), (400, &*"i".repeat(200), &*"z".repeat(200)));
    assert!(audio::shape(&vec![0.0; 16000]).bytes().all(|b| b == b'0') && audio::shape(&[]).is_empty());
}

/// Рисунок прямо из файла – тот же, что по звуку, прочитанному целиком.
#[test]
fn the_wave_of_a_file_is_the_wave_of_its_sound() {
    if no_ffmpeg() {
        return;
    }
    let p = folder("f-wave").join("з.wav");
    tone(&p, 440.0);
    let w = audio::wave(&p, None, &|| false).unwrap();
    assert_eq!(w, audio::shape(&audio::read(&p, None, &|| false).unwrap()));
    assert_eq!(w.len(), 80); // 2 секунды по 25 мс
}

/// Сила тона hz в секунде звука.
fn level(x: &[f32], hz: f32) -> f32 {
    let (mut a, mut b) = (0.0, 0.0);
    for (i, v) in x[8000..24000].iter().enumerate() {
        let t = i as f32 * hz * std::f32::consts::TAU / 16000.0;
        (a, b) = (a + v * t.sin(), b + v * t.cos());
    }
    (a * a + b * b).sqrt()
}

#[test]
fn the_player_keeps_its_address_after_a_rename_and_converts_once() {
    let d = folder("f-player");
    let rec = d.join("з.m4a");
    results::write(&rec, "звук").unwrap();
    let path = Arc::new(Mutex::new(rec.clone()));
    let find = path.clone();
    let p = Player::new(Arc::new(move |_| Some(find.lock().unwrap().clone()))).unwrap();
    let url = p.source("1", false)["url"].as_str().unwrap().to_string();
    assert_eq!(get(&url), "звук".as_bytes());
    std::fs::rename(&rec, d.join("новое.m4a")).unwrap(); // плеер файл не держит
    *path.lock().unwrap() = d.join("новое.m4a");
    assert_eq!(get(&url), "звук".as_bytes());
    std::fs::remove_file(d.join("новое.m4a")).unwrap();
    assert_eq!(p.source("1", false), json!({"error": "Файла записи нет"}));
    if no_ffmpeg() {
        return;
    }
    tone(&d.join("з.wav"), 440.0);
    std::fs::rename(d.join("з.wav"), d.join("з.mkv")).unwrap(); // такое окно само не играет
    *path.lock().unwrap() = d.join("з.mkv");
    let one = p.source("1", false);
    assert!(one["url"].as_str().unwrap().contains("/t/") && get(one["url"].as_str().unwrap()).len() > 1000, "{one}");
    assert_eq!(p.source("1", false), one);
    p.close();
    assert!(get(one["url"].as_str().unwrap()).is_empty()); // перекодированное убрано
}

#[test]
fn a_dictaphone_recording_keeps_both_sources_apart() {
    if no_ffmpeg() {
        return;
    }
    let d = folder("f-mix");
    let parts = [d.join("mic.wav"), d.join("sys.wav")];
    tone(&parts[0], 440.0);
    tone(&parts[1], 1000.0);
    let never = || false;
    let out = d.join("з.m4a");
    audio::mix(&parts, &out, true).unwrap();
    let [mix, mic, sys] = audio::tracks(&out, &never).unwrap().unwrap();
    let old = d.join("до переименования.m4a"); // помечена прежним именем программы
    let mut c = std::process::Command::new("ffmpeg");
    c.args(["-v", "error", "-y", "-i"]).arg(&out).args(["-map", "0", "-c", "copy"]);
    for (i, n) in ["mix", "mic", "sys"].iter().enumerate() {
        c.args([format!("-metadata:s:a:{i}"), format!("handler_name=sayso-{n}")]);
    }
    assert!(c.arg(&old).status().unwrap().success());
    assert_eq!(audio::tracks(&old, &never).unwrap(), Some([mix, mic, sys]));
    assert!((audio::duration(&out).unwrap() - 2.0).abs() < 0.1);
    let of = |t: usize| { let x = audio::read(&out, Some(t), &never).unwrap(); (level(&x, 440.0), level(&x, 1000.0)) };
    let (m, s, both) = (of(mic), of(sys), of(mix));
    assert!(m.0 > 50.0 * m.1 && s.1 > 50.0 * s.0 && both.0 > 0.3 * m.0 && both.1 > 0.3 * s.1, "{m:?} {s:?} {both:?}");
    audio::mix(&parts, &d.join("обычная.m4a"), false).unwrap();
    assert!(audio::tracks(&d.join("обычная.m4a"), &never).unwrap().is_none());
}

#[test]
fn a_file_that_is_not_sound_and_stop_during_reading() {
    if no_ffmpeg() {
        return;
    }
    let d = folder("f-not-sound");
    results::write(&d.join("битый.m4a"), "не звук").unwrap();
    assert!(audio::read(&d.join("битый.m4a"), None, &|| false).unwrap_err().to_string().contains("битый.m4a"));
    assert_eq!(audio::duration(&d.join("битый.m4a")), None);
    tone(&d.join("з.wav"), 440.0);
    let t = Instant::now();
    assert!(audio::read(&d.join("з.wav"), None, &|| true).unwrap_err().is::<audio::Cancelled>() && t.elapsed() < Duration::from_secs(5));
    assert!(audio::tracks(&d.join("з.wav"), &|| true).is_err()); // «Стоп» слышно и пока спрашивают о дорожках
}

/// Расшифровку, открытую на просмотр, подменить целиком нельзя – она пишется на месте; обрывков рядом не остаётся.
#[test]
fn a_file_being_read_is_still_written() {
    let p = folder("f-read").join("а.json");
    results::write(&p, "было").unwrap();
    #[cfg(windows)]
    let reader = std::os::windows::fs::OpenOptionsExt::share_mode(std::fs::OpenOptions::new().read(true), 3).open(&p).unwrap(); // как open() в Python
    results::write(&p, "стало").unwrap();
    #[cfg(windows)]
    drop(reader);
    results::write(&p, "ещё").unwrap();
    assert_eq!((results::read_text(&p).unwrap().as_str(), p.with_file_name("а.json.tmp").exists()), ("ещё", false));
}
