//! Журнал работы и ошибок: log.txt в папке данных. Что началось, чем кончилось и почему не вышло – чтобы разобраться потом.
//! Больше LIMIT – прежний становится log.old.txt, и начинается новый. Никуда не отправляется.
use std::io::Write;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use serde_json::Value;

use crate::places;
use crate::queue::Emit;

const LIMIT: u64 = 1_000_000;
static LAST: Mutex<String> = Mutex::new(String::new());

pub fn file() -> PathBuf {
    places::home().join("log.txt")
}

/// Дописать строку; то же самое подряд – один раз (окно спрашивает часто). Не получилось – не беда.
pub fn write(text: &str) {
    let mut last = LAST.lock().unwrap_or_else(|e| e.into_inner());
    if *last == text || cfg!(test) { // тесты – не в журнал пользователя
        return;
    }
    *last = text.into();
    add(&file(), text).ok();
}

fn add(p: &std::path::Path, text: &str) -> std::io::Result<()> {
    std::fs::create_dir_all(p.parent().unwrap())?;
    if p.metadata().is_ok_and(|m| m.len() > LIMIT) {
        std::fs::rename(p, p.with_file_name("log.old.txt"))?;
    }
    let line = format!("{}  {}\r\n", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"), text.trim().replace("\r\n", "\n").replace('\n', "\r\n    "));
    std::fs::OpenOptions::new().create(true).append(true).open(p)?.write_all(line.as_bytes()) // одной записью: строки потоков не смешаются
}

/// Событие для окна -> строка журнала; None – не для журнала (ход, перерисовка). name – имя записи по её id.
fn line(e: &Value, name: &dyn Fn(&str) -> String) -> Option<String> {
    let text = e["text"].as_str().unwrap_or("");
    let of = |what: &str| {
        let who = name(e["id"].as_str().unwrap_or(""));
        [what, &who, if who.is_empty() || text.is_empty() { "" } else { "– " }, text].iter().filter(|s| !s.is_empty()).map(|s| s.trim()).collect::<Vec<_>>().join(" ")
    };
    Some(match e["type"].as_str()? {
        "start" => of("Распознаётся:"),
        "done" => of("Готово:"),
        "stopped" => of("Остановлено:"),
        "error" => of("ОШИБКА:"),
        "note" => of("Запись:"),
        "rename_error" => of("ОШИБКА, имя не поменялось:"),
        "fatal" => format!("ОШИБКА: {text}"),
        "live" if e["kind"] == "error" => format!("ОШИБКА, текст на ходу: {text}"),
        "models" if !text.is_empty() => format!("Модели: {text}"),
        "models" if e["key"] != "" => format!("Модели: скачана {}", e["key"].as_str()?),
        "review" if !text.is_empty() => {
            // ключ вкладки – «id:модель»
            let who = name(e["id"].as_str()?.split(':').next()?);
            format!("{} {who} – {text}", if e["failed"] == true { "ОШИБКА, правки:" } else { "Правки:" })
        }
        "queue" => Some(e["message"].as_str()?).filter(|m| !m.is_empty()).map(|m| format!("Очередь: {m}"))?,
        _ => return None,
    })
}

/// Тот же emit, но важное – ещё и в журнал.
pub fn watch(emit: Emit, name: impl Fn(&str) -> String + Send + Sync + 'static) -> Emit {
    Arc::new(move |e: Value| {
        if let Some(l) = line(&e, &name) {
            write(&l);
        }
        emit(e);
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_what_matters_goes_into_the_log() {
        let name = |id: &str| if id == "1" { "Встреча.m4a".to_string() } else { String::new() };
        let l = |e: Value| line(&e, &name).unwrap_or_default();
        assert_eq!(l(json!({"type": "error", "id": "1", "text": "нет места"})), "ОШИБКА: Встреча.m4a – нет места");
        assert_eq!(l(json!({"type": "error", "id": "2", "text": "нет места"})), "ОШИБКА: нет места");
        assert_eq!(l(json!({"type": "done", "id": "1", "text": "", "people": 2})), "Готово: Встреча.m4a");
        assert_eq!(l(json!({"type": "review", "id": "1:whisper-medium", "text": "не вышло", "done": false, "failed": true})), "ОШИБКА, правки: Встреча.m4a – не вышло");
        assert_eq!(l(json!({"type": "live", "kind": "error", "text": "не успевает"})), "ОШИБКА, текст на ходу: не успевает");
        for e in [json!({"type": "progress", "id": "1", "what": "3 / 7"}), json!({"type": "live", "kind": "text", "text": "слова встречи"}),
                  json!({"type": "queue", "message": ""}), json!({"type": "models", "text": "", "key": ""}), json!({"type": "leave"})] {
            assert_eq!(l(e), "");
        }
    }

    #[test]
    fn a_big_log_starts_over_and_keeps_the_old_one() {
        let p = crate::testing::folder("journal").join("log.txt");
        std::fs::write(&p, vec![b'x'; LIMIT as usize + 1]).unwrap();
        add(&p, "первая\nи вторая").unwrap();
        add(&p, "третья").unwrap();
        let text = std::fs::read_to_string(&p).unwrap();
        assert!(p.with_file_name("log.old.txt").exists() && text.lines().count() == 3 && text.contains("\r\n    и вторая\r\n") && text.ends_with("  третья\r\n"));
    }
}
