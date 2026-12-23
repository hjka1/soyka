//! sayso на Rust: запись -> текст -> спикеры -> те же файлы, что пишет Python; очередь и всё, что нужно окну.
//! Соответствие модулям Python – в первой строке каждого файла.
pub mod api;
pub mod apply;
pub mod asr;
pub mod audio;
pub mod bring;
pub mod chunks;
pub mod cpu;
pub mod dictaphone;
pub mod diarizer;
pub mod estimate;
pub mod journal;
pub mod live;
pub mod models;
pub mod people;
pub mod pipeline;
pub mod places;
pub mod player;
pub mod progress;
pub mod queue;
pub mod recorder;
pub mod rename;
pub mod results;
pub mod session;
pub mod speakers;
pub mod transcript;
pub mod voices;
pub mod whisper;

/// Слово: время в секундах от начала записи, текст с пробелом впереди (фраза – слова подряд).
#[derive(Debug, Clone, PartialEq)]
pub struct Word {
    pub start: f64,
    pub end: f64,
    pub text: String,
}

/// Откуда фраза в записи диктофона.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Src {
    Mic,
    Sys,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    pub start: f64,
    pub end: f64,
    pub text: String,
    pub words: Vec<Word>,
    pub src: Option<Src>, // только у фраз с текста на ходу
}

pub const SR: usize = 16000;

/// Отрезок звука между секундами a и b.
pub fn clip(samples: &[f32], a: f64, b: f64) -> &[f32] {
    let hi = ((b * SR as f64) as usize).min(samples.len());
    let lo = ((a * SR as f64) as usize).min(hi);
    &samples[lo..hi]
}

/// Округление до сотых и десятых, как round(v, n) в Python.
pub fn round(v: f64, digits: usize) -> f64 {
    format!("{v:.digits$}").parse().unwrap()
}

/// Номер первого из наибольших, как max в Python.
pub fn first_max(values: impl Iterator<Item = f64>) -> usize {
    let mut best = (0, f64::MIN);
    for (i, v) in values.enumerate() {
        if v > best.1 {
            best = (i, v);
        }
    }
    best.0
}

#[cfg(test)]
pub mod testing {
    /// Пустая папка теста внутри target\ (не во временной папке пользователя).
    pub fn folder(name: &str) -> std::path::PathBuf {
        let d = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("target").join("tests").join(name);
        std::fs::remove_dir_all(&d).ok();
        std::fs::create_dir_all(&d).unwrap();
        d
    }
}
