//! Где лежат данные программы и её настройки. Папка данных: SOYKA_HOME, иначе %LOCALAPPDATA%\soyka-rust –
//! своя, чтобы проба не трогала очередь и настройки нынешней программы.
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Map, Value};

const PATHS: [&str; 2] = ["models_dir", "recordings_dir"];

#[cfg(test)]
thread_local! { static HOME: std::cell::RefCell<Option<PathBuf>> = const { std::cell::RefCell::new(None) }; }

/// Папка данных теста – для этого потока и тех, что он запустит через spawn: тесты идут рядом и не мешают друг другу.
#[cfg(test)]
pub fn use_home(d: Option<PathBuf>) {
    HOME.with(|h| *h.borrow_mut() = d);
}

/// Данные пользователя тестам недоступны, даже если тест забыл назвать свою папку.
#[cfg(test)]
pub fn home() -> PathBuf {
    HOME.with(|h| h.borrow().clone()).unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("target").join("tests").join("ничья"))
}

/// Поток программы. Все потоки – через неё: в тестах с потоком идёт и папка данных.
pub fn spawn<T: Send + 'static>(run: impl FnOnce() -> T + Send + 'static) -> std::thread::JoinHandle<T> {
    #[cfg(test)]
    let run = {
        let home = home();
        move || { use_home(Some(home)); run() }
    };
    std::thread::spawn(run)
}

#[cfg(not(test))]
pub fn home() -> PathBuf {
    if let Some(p) = std::env::var_os("SOYKA_HOME") {
        return p.into();
    }
    PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap_or_else(|| ".".into())).join("soyka-rust")
}

fn user() -> PathBuf {
    if cfg!(test) {
        return home().join("user");
    }
    std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).unwrap_or_else(|| ".".into()).into()
}

fn settings_file() -> PathBuf {
    home().join("settings.json")
}

/// Ключ, у которого вместо строки что-то другое.
fn wrong(data: &Map<String, Value>) -> Option<&'static str> {
    PATHS.into_iter().chain(["default_model", "me"]).find(|k| data.get(*k).is_some_and(|v| !v.is_string()))
}

pub fn settings() -> Result<Map<String, Value>> {
    let p = settings_file();
    let read = || -> Result<Map<String, Value>> {
        let data = match read_json(&p)? {
            None => return Ok(Map::new()),
            Some(Value::Object(data)) => data,
            Some(_) => bail!("ожидается {{\"models_dir\": \"путь\"}}"),
        };
        match wrong(&data) {
            Some(k) => bail!("{k} должен быть строкой-путём"),
            None => Ok(data),
        }
    };
    read().map_err(|e| anyhow!("{} не читается ({e}): исправьте или удалите его, тогда будут настройки по умолчанию", p.display()))
}

/// Программа с этой папкой данных – одна: вторая писала бы ту же очередь и те же настройки поверх первой. Метку держит
/// открытый файл, поэтому она пропадает вместе с программой, даже если та упала.
pub struct Claim(std::fs::File);

/// None – папка занята другой запущенной программой.
pub fn claim() -> std::io::Result<Option<Claim>> {
    std::fs::create_dir_all(home())?;
    let mut o = std::fs::OpenOptions::new();
    #[cfg(windows)]
    std::os::windows::fs::OpenOptionsExt::share_mode(&mut o, 1); // другим – только читать, чьё окно
    match o.create(true).write(true).truncate(true).open(home().join("soyka.lock")) {
        Err(e) if crate::results::is_busy(&e) => Ok(None),
        r => Ok(Some(Claim(r?))),
    }
}

impl Claim {
    /// Записать своё окно: вторая копия покажет его.
    pub fn window(&mut self, id: isize) {
        std::io::Write::write_all(&mut self.0, format!("{} {id}", std::process::id()).as_bytes()).ok();
    }
}

/// (процесс, окно) программы, которая держит папку данных.
pub fn claimed_by() -> Option<(u32, isize)> {
    let text = std::fs::read_to_string(home().join("soyka.lock")).ok()?;
    let (pid, id) = text.split_once(' ')?;
    Some((pid.parse().ok()?, id.parse().ok()?))
}

static SAVING: Mutex<()> = Mutex::new(());

/// JSON из файла; None – файла нет. Метку BOM, которую дописывает Блокнот, пропускает.
pub fn read_json(p: &Path) -> Result<Option<Value>> {
    let bytes = match std::fs::read(p) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        r => r?,
    };
    Ok(Some(serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes))?))
}

/// Испорченный файл – копией рядом, прежде чем писать поверх: «queue (испорчен 2026-12-23 15-08-01).json». -> её имя.
pub fn set_aside(p: &Path) -> std::io::Result<String> {
    let when = chrono::Local::now().format("%Y-%m-%d %H-%M-%S");
    let copy = p.with_file_name(format!("{} (испорчен {when}){}", crate::results::stem(p), crate::results::ext(p)));
    std::fs::copy(p, &copy)?;
    let name = crate::results::name(&copy);
    crate::journal::write(&format!("ОШИБКА, {} не читается: копия – {name}", p.display()));
    Ok(name)
}

/// Изменить настройки; null убирает ключ. Файл подменяется целиком: чтение посреди записи не примет его за испорченный.
/// Испорченный файл начинается заново (что уцелело – остаётся), а прежний лежит копией рядом. Не прочитался вовсе (занят,
/// диск) – ошибка: иначе вместо всех настроек остались бы только новые.
pub fn save_settings(changes: Value) -> Result<()> {
    let _one = SAVING.lock().unwrap_or_else(|e| e.into_inner());
    let p = settings_file();
    let mut data = match read_json(&p) {
        Ok(None) => Map::new(),
        Ok(Some(Value::Object(data))) if wrong(&data).is_none() => data,
        Err(e) if e.is::<std::io::Error>() => return Err(e.context("настройки не сохранились: прежние не прочитались")),
        broken => {
            set_aside(&p).context("настройки не сохранились: прежние испорчены, и копия их не записалась")?;
            let mut data = if let Ok(Some(Value::Object(data))) = broken { data } else { Map::new() };
            while let Some(k) = wrong(&data) {
                data.shift_remove(k);
            }
            data
        }
    };
    for (k, v) in changes.as_object().into_iter().flatten() {
        if v.is_null() { data.shift_remove(k); } else { data.insert(k.clone(), v.clone()); }
    }
    write_whole(&p, &pretty(&Value::Object(data)))
}

/// Записать файл через временный: прерванная запись не оставит половину.
pub fn write_whole(path: &Path, text: &str) -> Result<()> {
    Ok(write_bytes(path, crate::results::newlines(text).as_bytes())?)
}

/// То же для байтов. sync – чтобы и после отключения питания файл был прежним или новым, а не пустым.
pub fn write_bytes(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    std::fs::create_dir_all(path.parent().unwrap())?;
    let tmp = with_suffix(path, ".tmp");
    let write = || {
        let mut f = std::fs::File::create(&tmp)?;
        std::io::Write::write_all(&mut f, bytes)?;
        f.sync_all()?;
        drop(f);
        std::fs::rename(&tmp, path)
    };
    write().inspect_err(|_| { std::fs::remove_file(&tmp).ok(); })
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
    let p = if p.is_absolute() { p } else { home().join(p.to_string_lossy().trim_start_matches(['/', '\\'])) };
    Ok(std::path::absolute(&p).unwrap_or(p)) // «C:/папка/../модели» Проводник не понимает и открывает «Документы»
}

pub fn models() -> Result<PathBuf> {
    folder("models_dir", "models".into())
}

pub fn recordings() -> Result<PathBuf> {
    folder("recordings_dir", recordings_in(&documents()))
}

/// Папка записей по умолчанию. До 0.4.0 она называлась по-русски: у кого такая уже есть, остаётся с ней, записи не
/// переезжают и не делятся на две папки.
fn recordings_in(documents: &Path) -> PathBuf {
    let old = documents.join("Записи Soyka");
    if old.is_dir() { old } else { documents.join("Soyka Recordings") }
}

/// «Документы» человека: их могли перенести в OneDrive или на другой диск.
fn documents() -> PathBuf {
    #[cfg(all(windows, not(test)))]
    unsafe {
        use windows_sys::Win32::{System::Com::CoTaskMemFree, UI::Shell::{FOLDERID_Documents, SHGetKnownFolderPath}};
        let mut p = std::ptr::null_mut();
        let got = SHGetKnownFolderPath(&FOLDERID_Documents, 0, std::ptr::null_mut(), &mut p) >= 0;
        let path = got.then(|| {
            let len = (0..).take_while(|&i| *p.add(i) != 0).count();
            PathBuf::from(<std::ffi::OsString as std::os::windows::ffi::OsStringExt>::from_wide(std::slice::from_raw_parts(p, len)))
        });
        CoTaskMemFree(p.cast());
        if let Some(path) = path {
            return path;
        }
    }
    user().join("Documents")
}

pub fn default_model() -> Result<String> {
    text("default_model")
}

/// Имя пользователя («Я»); пусто – не назвался или настройки испорчены.
pub fn me() -> String {
    text("me").unwrap_or_default()
}

/// Устройство, выбранное для источника диктофона («mic», «sys»): (id, имя); None – как в Windows.
pub fn device(source: &str) -> Option<(String, String)> {
    let v = settings().ok()?.get(&format!("rec_{source}"))?.clone();
    Some((v["id"].as_str()?.into(), v["name"].as_str()?.into()))
}

pub fn set_device(source: &str, chosen: Option<(&str, &str)>) -> Result<()> {
    save_settings(json!({format!("rec_{source}"): chosen.map(|(id, name)| json!({"id": id, "name": name}))}))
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

/// Вид окна; непонятное значение – по умолчанию (первое, а язык – как в Windows).
pub fn look() -> Value {
    let s = settings().unwrap_or_default();
    let pick = |k: &str| look_values(k).into_iter().find(|v| s.get(k) == Some(v)).unwrap_or_else(|| if k == "lang" { json!(system_lang()) } else { look_values(k).remove(0) });
    json!({"theme": pick("theme"), "lang": pick("lang"), "calm": pick("calm"), "glass": pick("glass")})
}

/// Язык Windows: русский – ru, любой другой – en.
fn system_lang() -> &'static str {
    #[cfg(all(windows, not(test)))]
    if unsafe { windows_sys::Win32::Globalization::GetUserDefaultUILanguage() } & 0x3ff != 0x19 { // основной язык без страны; 0x19 – русский
        return "en";
    }
    "ru"
}

/// Слово на языке программы – для имён, что попадают в расшифровки, и окон Windows. Надписи и сообщения переводит страница (ui/en.js).
pub fn word<'a>(ru: &'a str, en: &'a str) -> &'a str {
    if look()["lang"] == "en" { en } else { ru }
}

pub fn look_values(key: &str) -> Vec<Value> {
    match key {
        "theme" => vec![json!("auto"), json!("light"), json!("dark")],
        "lang" => vec![json!("ru"), json!("en")],
        "calm" => vec![json!(false), json!(true)],
        "glass" => vec![json!(true), json!(false)],
        _ => vec![],
    }
}
