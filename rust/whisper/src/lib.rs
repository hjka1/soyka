//! Whisper для sayso: простые функции C поверх движка (engine/). Ответы – строки JSON, их отдают обратно в
//! sayso_whisper_free. Кто вызывает – ../src/whisper.rs.
use std::ffi::{c_char, c_void, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};

use serde_json::{json, Value};
use whisper_rs::{list_gpu_devices, Error, FullCallbacks, FullParams, GPUDeviceType, SamplingStrategy, Whisper, WhisperOptions};

pub struct Engine {
    whisper: Whisper,
    threads: i32,
}

/// Спрашивают перед каждым словом: true – бросить кусок.
type Stop = extern "C" fn(*const c_void) -> bool;

fn answer(v: Value) -> *mut c_char {
    CString::new(v.to_string()).unwrap_or_default().into_raw() // в JSON нулевых байтов нет
}

/// Паника не должна выйти за пределы библиотеки.
fn guarded(f: impl FnOnce() -> Result<Value, String>) -> *mut c_char {
    let r = catch_unwind(AssertUnwindSafe(f)).unwrap_or_else(|_| Err("ошибка внутри движка".into()));
    answer(r.unwrap_or_else(|e| json!({"error": e})))
}

/// # Safety
/// s – строка C в UTF-8.
unsafe fn text(s: *const c_char) -> String {
    CStr::from_ptr(s).to_string_lossy().into_owned()
}

/// Видеокарты: [{"index", "name", "discrete"}].
#[no_mangle]
pub extern "C" fn sayso_whisper_cards() -> *mut c_char {
    guarded(|| Ok(list_gpu_devices().iter().map(|d| json!({"index": d.index, "name": d.description, "discrete": d.device_type == GPUDeviceType::Gpu})).collect()))
}

/// Загрузить модель; card – номер видеокарты, -1 – процессор. Ответ {} или {"error"}; движок – в out.
/// # Safety
/// path – строка C, out – куда записать.
#[no_mangle]
pub unsafe extern "C" fn sayso_whisper_open(path: *const c_char, threads: i32, card: i32, out: *mut *mut Engine) -> *mut c_char {
    let path = text(path);
    guarded(|| {
        let options = WhisperOptions { n_threads: threads, use_gpu: card >= 0, gpu_device: card.max(0) };
        let whisper = Whisper::with_options(&path, options).map_err(|e| e.to_string())?;
        if card >= 0 && !whisper.on_gpu() {
            return Err("видеокарта не запустилась".into());
        }
        *out = Box::into_raw(Box::new(Engine { whisper, threads }));
        Ok(json!({}))
    })
}

/// Кусок до 30 с (16 кГц) -> {"lang", "words": [[с, по, "слово"]]}, секунды – от начала куска; {"stopped"}; {"error"}.
/// lang – код языка или пусто: определить.
/// # Safety
/// engine – из sayso_whisper_open, samples – n чисел, lang – строка C; один вызов за раз.
#[no_mangle]
pub unsafe extern "C" fn sayso_whisper_run(engine: *mut Engine, samples: *const f32, n: usize, lang: *const c_char, stop: Stop, data: *const c_void) -> *mut c_char {
    let (engine, samples, lang) = (&mut *engine, std::slice::from_raw_parts(samples, n), text(lang));
    let data = data as usize; // указатель не Send, а отмену спрашивают в этом же потоке
    guarded(|| {
        let params = FullParams {
            strategy: SamplingStrategy::BeamSearch, // пять вариантов
            n_threads: engine.threads,
            n_max_text_ctx: 0, // без подсказки прошлым текстом: меньше зацикливаний
            language: (!lang.is_empty()).then_some(lang),
            token_timestamps: true,
            suppress_nst: true, // без «[музыка]» и нот
            finish_tail: true,  // куски уже вырезаны по речи
            ..Default::default()
        };
        let mut callbacks = FullCallbacks { should_abort: Some(Box::new(move || stop(data as *const c_void))), ..Default::default() };
        let segments = match engine.whisper.full_stream(&params, samples, &mut callbacks) {
            Err(Error::Aborted) => return Ok(json!({"stopped": true})),
            r => r.map_err(|e| e.to_string())?,
        };
        let sec = |t: i64| (t as f64 / 100.0).clamp(0.0, n as f64 / 16000.0);
        let words: Vec<Value> = segments.iter().flat_map(|s| engine.whisper.words(s)).map(|w| json!([sec(w.start), sec(w.end), w.text])).collect();
        Ok(json!({"lang": Whisper::lang_str(engine.whisper.lang_id()), "words": words}))
    })
}

/// # Safety
/// s – ответ одной из функций выше.
#[no_mangle]
pub unsafe extern "C" fn sayso_whisper_free(s: *mut c_char) {
    drop(CString::from_raw(s));
}

/// # Safety
/// engine – из sayso_whisper_open, больше не нужен.
#[no_mangle]
pub unsafe extern "C" fn sayso_whisper_close(engine: *mut Engine) {
    drop(Box::from_raw(engine));
}
