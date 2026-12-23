//! Whisper: движок в отдельной библиотеке sayso_whisper.dll рядом с программой (whisper/), процессор и любая видеокарта
//! с Vulkan (asr/whisper.py).
use std::ffi::{c_char, c_void, CStr, CString};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use anyhow::{anyhow, bail, Context, Result};
use serde_json::Value;

use crate::pipeline::Stop;
use crate::{asr, chunks, cpu, Segment, Word};

const DLL: &str = "sayso_whisper.dll";
const SURE: f64 = 5.0; // секунд речи, чтобы запомнить язык на всю запись
const MIN_SAMPLES: usize = 1600; // 0,1 с: короче движок не принимает

/// Где библиотека, если не рядом с программой: тесты cargo запускает из своих папок.
pub static FOLDER: OnceLock<PathBuf> = OnceLock::new();

type Raw = *mut c_void;
type Asked = extern "C" fn(*const c_void) -> bool;

struct Lib {
    cards: unsafe extern "C" fn() -> *mut c_char,
    open: unsafe extern "C" fn(*const c_char, i32, i32, *mut Raw) -> *mut c_char,
    run: unsafe extern "C" fn(Raw, *const f32, usize, *const c_char, Asked, *const c_void) -> *mut c_char,
    free: unsafe extern "C" fn(*mut c_char),
    close: unsafe extern "C" fn(Raw),
}

/// Библиотека грузится при первом обращении и остаётся до конца программы.
fn lib() -> Result<&'static Lib> {
    static LIB: OnceLock<Result<Lib, String>> = OnceLock::new();
    let load = || -> Result<Lib> {
        let beside = || std::env::current_exe().map(|exe| exe.with_file_name(DLL));
        let path = FOLDER.get().map_or_else(beside, |d| Ok(d.join(DLL)))?;
        if !path.exists() {
            bail!("рядом с программой нет {DLL}");
        }
        // SAFETY: имена и виды функций – как в whisper/src/lib.rs; библиотека не выгружается (forget)
        unsafe {
            let l = libloading::Library::new(path)?;
            let lib = Lib { cards: *l.get(b"sayso_whisper_cards")?, open: *l.get(b"sayso_whisper_open")?, run: *l.get(b"sayso_whisper_run")?,
                            free: *l.get(b"sayso_whisper_free")?, close: *l.get(b"sayso_whisper_close")? };
            std::mem::forget(l);
            Ok(lib)
        }
    };
    LIB.get_or_init(|| load().map_err(|e| format!("{e:#}"))).as_ref().map_err(|e| anyhow!("Whisper не загрузился: {e}"))
}

impl Lib {
    fn answer(&self, s: *mut c_char) -> Result<Value> {
        // SAFETY: s – строка JSON от этой же библиотеки, она её и освобождает
        let v: Value = unsafe {
            let v = serde_json::from_slice(CStr::from_ptr(s).to_bytes());
            (self.free)(s);
            v?
        };
        match v["error"].as_str() {
            Some(e) => bail!("Whisper: {e}"),
            None => Ok(v),
        }
    }
}

pub struct Engine {
    lib: &'static Lib,
    raw: Raw,
    lang: Option<String>, // язык записи: заданный или определённый по первому длинному куску с речью
}

// SAFETY: движок не привязан к потоку, а &mut self не даёт звать его из двух сразу
unsafe impl Send for Engine {}

impl Drop for Engine {
    fn drop(&mut self) {
        // SAFETY: raw – от open, больше никем не используется
        unsafe { (self.lib.close)(self.raw) }
    }
}

extern "C" fn asked(stop: *const c_void) -> bool {
    // SAFETY: сюда приходит &Stop из recognize_at, он живёт весь вызов
    unsafe { &*stop.cast::<Stop>() }.requested()
}

impl Engine {
    /// card – название видеокарты; None – процессор.
    pub fn load(file: &Path, card: Option<&str>, threads: i32) -> Result<Self> {
        let lib = lib()?;
        let index = match card {
            None => -1,
            Some(name) => {
                // SAFETY: функция без условий
                let cards = lib.answer(unsafe { (lib.cards)() })?;
                let cards = cards.as_array().cloned().unwrap_or_default();
                let found = cards.iter().find(|c| c["name"] == name).or_else(|| cards.iter().find(|c| c["discrete"] == true)).or(cards.first());
                found.and_then(|c| c["index"].as_i64()).context("Whisper: видеокарта не найдена, выберите устройство «Процессор»")? as i32
            }
        };
        let path = CString::new(file.to_string_lossy().as_bytes())?;
        let mut raw = std::ptr::null_mut();
        // SAFETY: path и raw живут весь вызов
        lib.answer(unsafe { (lib.open)(path.as_ptr(), threads, index, &mut raw) }).with_context(|| format!("модель не загрузилась: {}", file.display()))?;
        Ok(Self { lib, raw, lang: None })
    }

    /// Новая запись. Язык «auto» определяется один раз; detected – уже определённый до остановки.
    pub fn start(&mut self, lang: &str, detected: Option<&str>) {
        self.lang = if lang == "auto" { detected } else { Some(lang) }.map(String::from);
    }

    pub fn lang(&self) -> Option<&str> {
        self.lang.as_deref()
    }

    /// Кусок записи от lo до hi секунд -> фразы со временем записи; None – попросили остановиться.
    pub fn recognize_at(&mut self, samples: &[f32], lo: f64, hi: f64, stop: &Stop) -> Result<Option<Vec<Segment>>> {
        let part = crate::clip(samples, lo, hi);
        if part.len() < MIN_SAMPLES {
            return Ok(Some(vec![]));
        }
        let lang = CString::new(self.lang.as_deref().unwrap_or(""))?;
        let _fast = cpu::FullSpeed::new();
        // SAFETY: raw – от open; part, lang и stop живут весь вызов
        let v = self.lib.answer(unsafe { (self.lib.run)(self.raw, part.as_ptr(), part.len(), lang.as_ptr(), asked, (stop as *const Stop).cast()) })?;
        if v["stopped"] == true {
            return Ok(None);
        }
        let words = words(&v).context("Whisper: непонятный ответ движка")?;
        if self.lang.is_none() && hi - lo >= SURE && !words.is_empty() { // по кашлю или одному слову языка не понять
            self.lang = v["lang"].as_str().map(String::from);
        }
        Ok(Some(asr::shifted(chunks::to_segments(words), lo)))
    }
}

fn words(v: &Value) -> Option<Vec<Word>> {
    let word = |w: &Value| Some(Word { start: w[0].as_f64()?, end: w[1].as_f64()?, text: w[2].as_str()?.into() });
    v["words"].as_array()?.iter().map(word).filter(|w| w.as_ref().is_none_or(|w| !w.text.trim().is_empty())).collect()
}
