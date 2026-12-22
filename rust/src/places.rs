//! Где лежат данные программы и её настройки (places.py). Папка данных: SAYSO_HOME, иначе %LOCALAPPDATA%\sayso-rust –
//! своя, чтобы проба не трогала очередь и настройки нынешней программы.
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use anyhow::{anyhow, bail, Result};
use serde_json::{json, Map, Value};

const PATHS: [&str; 2] = ["models_dir", "recordings_dir"];

pub fn home() -> PathBuf {
    if let Some(p) = std::env::var_os("SAYSO_HOME") {
        return p.into();
    }
    PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap_or_else(|| ".".into())).join("sayso-rust")
}

fn user() -> PathBuf {
    std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).unwrap_or_else(|| ".".into()).into()
}

pub fn settings() -> Result<Map<String, Value>> {
    let p = home().join("settings.json");
    let read = || -> Result<Map<String, Value>> {
        if !p.exists() {
            return Ok(Map::new());
        }
        let Value::Object(data) = serde_json::from_str(&std::fs::read_to_string(&p)?)? else { bail!("ожидается {{\"models_dir\": \"путь\"}}") };
        for k in PATHS.iter().chain(&["default_model", "me"]) {
            if data.get(*k).is_some_and(|v| !v.is_string()) {
                bail!("{k} должен быть строкой-путём");
            }
        }
        Ok(data)
    };
    read().map_err(|e| anyhow!("{} не читается ({e}): исправьте или удалите его, тогда будут настройки по умолчанию", p.display()))
}

static SAVING: Mutex<()> = Mutex::new(());

/// Изменить настройки; null убирает ключ. Файл подменяется целиком: чтение посреди записи не примет его за испорченный.
pub fn save_settings(changes: Value) -> Result<()> {
    let _one = SAVING.lock().unwrap();
    let mut data = settings().unwrap_or_default();
    for (k, v) in changes.as_object().into_iter().flatten() {
        if v.is_null() { data.shift_remove(k); } else { data.insert(k.clone(), v.clone()); }
    }
    write_whole(&home().join("settings.json"), &pretty(&Value::Object(data)))
}

/// Записать файл через временный: прерванная запись не оставит половину.
pub fn write_whole(path: &Path, text: &str) -> Result<()> {
    std::fs::create_dir_all(path.parent().unwrap())?;
    let tmp = with_suffix(path, ".tmp");
    std::fs::write(&tmp, crate::results::newlines(text))?;
    Ok(std::fs::rename(&tmp, path)?)
}

pub fn with_suffix(path: &Path, tail: &str) -> PathBuf {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(tail);
    path.with_file_name(name)
}

/// JSON с отступом в один пробел, как json.dumps(..., indent=1).
pub fn pretty(v: &Value) -> String {
    let mut out = vec![];
    let mut ser = serde_json::Serializer::with_formatter(&mut out, serde_json::ser::PrettyFormatter::with_indent(b" "));
    serde::Serialize::serialize(v, &mut ser).unwrap();
    String::from_utf8(out).unwrap()
}

/// JSON в одну строку с пробелами после «,» и «:», как json.dumps в Python (отпечатки расшифровок считаются по нему).
pub fn json_line(v: &Value) -> String {
    struct Python;
    impl serde_json::ser::Formatter for Python {
        fn begin_array_value<W: ?Sized + std::io::Write>(&mut self, w: &mut W, first: bool) -> std::io::Result<()> {
            if first { Ok(()) } else { w.write_all(b", ") }
        }
        fn begin_object_key<W: ?Sized + std::io::Write>(&mut self, w: &mut W, first: bool) -> std::io::Result<()> {
            if first { Ok(()) } else { w.write_all(b", ") }
        }
        fn begin_object_value<W: ?Sized + std::io::Write>(&mut self, w: &mut W) -> std::io::Result<()> {
            w.write_all(b": ")
        }
    }
    let mut out = vec![];
    serde::Serialize::serialize(v, &mut serde_json::Serializer::with_formatter(&mut out, Python)).unwrap();
    String::from_utf8(out).unwrap()
}

fn text(key: &str) -> Result<String> {
    Ok(settings()?.get(key).and_then(Value::as_str).unwrap_or_default().to_string())
}

fn folder(key: &str, default: PathBuf) -> Result<PathBuf> {
    let set = text(key)?;
    let p = if set.is_empty() { default } else if let Some(rest) = set.strip_prefix('~') { user().join(rest.trim_start_matches(['/', '\\'])) } else { set.into() };
    Ok(if p.is_absolute() { p } else { home().join(p.to_string_lossy().trim_start_matches(['/', '\\'])) })
}

pub fn models() -> Result<PathBuf> {
    folder("models_dir", "models".into())
}

pub fn recordings() -> Result<PathBuf> {
    folder("recordings_dir", user().join("Documents").join("Записи sayso"))
}

pub fn default_model() -> Result<String> {
    text("default_model")
}

/// Имя пользователя («Я»); пусто – не назвался или настройки испорчены.
pub fn me() -> String {
    text("me").unwrap_or_default()
}

pub fn voices() -> PathBuf {
    home().join("voices")
}

pub fn runs() -> PathBuf {
    home().join("calibration").join("runs.jsonl")
}

pub fn recognized() -> PathBuf {
    home().join("calibration").join("recognized.jsonl")
}

pub fn queue() -> PathBuf {
    home().join("queue.json")
}

/// Вид окна; непонятное значение – по умолчанию (первое).
pub fn look() -> Value {
    let s = settings().unwrap_or_default();
    let pick = |k: &str| look_values(k).into_iter().find(|v| s.get(k) == Some(v)).unwrap_or_else(|| look_values(k).remove(0));
    json!({"theme": pick("theme"), "font": pick("font"), "calm": pick("calm")})
}

pub fn look_values(key: &str) -> Vec<Value> {
    match key {
        "theme" => vec![json!("auto"), json!("light"), json!("dark")],
        "font" => vec![json!("inter"), json!("segoe")],
        "calm" => vec![json!(false), json!(true)],
        _ => vec![],
    }
}
