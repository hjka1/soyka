//! GigaAM (v4 RNN-T и Multilingual-v2) через transcribe.cpp: процессор и любая видеокарта с Vulkan.
use std::path::Path;

use anyhow::{bail, Context, Result};
use transcribe_cpp as tc;

use crate::{chunks, Segment, Word};

pub const TAG: &str = "gigaam-v4-rnnt-cpp";
const MIN_SAMPLES: usize = 400; // 25 мс, окно спектра: короче библиотека не принимает

pub struct Recognizer {
    session: tc::Session,
    pub device: String,
    pub lang: Option<String>, // None – модель определит сама
}

pub fn vulkan_card(devices: Vec<tc::Device>) -> Option<tc::Device> {
    devices.into_iter().filter_map(|d| Some((rank(&d.kind, d.device_type, d.memory_total)?, d))).max_by_key(|d| d.0).map(|d| d.1)
}

/// Дискретная видеокарта важнее встроенной, из равных – та, где больше памяти. Программные не в счёт.
fn rank(kind: &str, device: tc::DeviceType, memory: u64) -> Option<(bool, u64)> {
    (kind == "vulkan" && matches!(device, tc::DeviceType::Gpu | tc::DeviceType::Igpu)).then_some((device == tc::DeviceType::Gpu, memory))
}

/// Загрузить устройства ggml: они общие у transcribe.cpp и Whisper. Повторный вызов ничего не меняет.
pub fn start_ggml() -> Result<()> {
    tc::disable_logging();
    tc::init_backends_default().context("transcribe.cpp не загрузился")?;
    Ok(())
}

/// Устройство по ключу: cpu или vulkan.
pub fn device_of(key: &str) -> Result<tc::Device> {
    start_ggml()?;
    let found = match key {
        "cpu" => tc::devices().into_iter().find(|d| d.kind == "cpu"),
        "vulkan" => vulkan_card(tc::devices()),
        other => bail!("устройство «{other}» неизвестно. Можно: cpu, vulkan"),
    };
    found.with_context(|| format!("устройство «{key}» на этом компьютере не найдено"))
}

impl Recognizer {
    pub fn load(file: &Path, device: &str, threads: i32) -> Result<Self> {
        let card = device_of(device)?;
        let device = card.description.clone();
        let model = tc::Model::load_with(file, &tc::ModelOptions { device: Some(card), ..Default::default() })
            .with_context(|| format!("модель не загрузилась: {}", file.display()))?;
        let session = model.session_with(&tc::SessionOptions { n_threads: threads, ..Default::default() })?;
        Ok(Self { session, device, lang: None })
    }

    /// Кусок записи от lo до hi секунд -> фразы со временем записи.
    pub fn recognize_at(&mut self, samples: &[f32], lo: f64, hi: f64) -> Result<Vec<Segment>> {
        Ok(shifted(self.recognize(crate::clip(samples, lo, hi))?, lo))
    }

    /// Кусок до 30 с -> фразы со временем от начала куска.
    pub fn recognize(&mut self, samples: &[f32]) -> Result<Vec<Segment>> {
        if samples.len() < MIN_SAMPLES {
            return Ok(vec![]);
        }
        let options = tc::RunOptions { timestamps: tc::TimestampKind::Token, language: self.lang.clone(), ..Default::default() };
        let r = self.session.run(samples, &options)?;
        let tokens = r.tokens.iter().map(|t| (t.text.as_str(), t.t0_ms as f64 / 1000.0, t.t1_ms as f64 / 1000.0));
        Ok(chunks::to_segments(token_words(tokens)))
    }
}

/// Время от начала куска -> время записи.
pub fn shifted(mut segments: Vec<Segment>, by: f64) -> Vec<Segment> {
    for s in &mut segments {
        (s.start, s.end) = (s.start + by, s.end + by);
        s.words.iter_mut().for_each(|w| (w.start, w.end) = (w.start + by, w.end + by));
    }
    segments
}

/// Токены -> слова: пробел (или «▁») в начале токена открывает новое слово. Конец слова – конец последнего
/// токена с буквой или цифрой: знак препинания модель часто выдаёт уже в паузе.
pub fn token_words<'a>(tokens: impl Iterator<Item = (&'a str, f64, f64)>) -> Vec<Word> {
    let mut groups: Vec<Vec<(String, f64, f64)>> = vec![];
    for (text, start, end) in tokens {
        let text = text.replace('▁', " ");
        if groups.is_empty() || text.starts_with(' ') {
            groups.push(vec![]);
        }
        groups.last_mut().unwrap().push((text, start, end));
    }
    let mut words = vec![];
    for g in groups {
        let text: String = g.iter().map(|t| t.0.as_str()).collect();
        let text = text.trim();
        if text.is_empty() {
            continue;
        }
        let end = g.iter().rev().find(|t| t.0.chars().any(char::is_alphanumeric)).unwrap_or(g.last().unwrap()).2;
        words.push(Word { start: g[0].1, end, text: format!(" {text}") });
    }
    words
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_discrete_card_wins_even_with_less_memory() {
        use tc::DeviceType::*;
        assert!(rank("vulkan", Gpu, 6) > rank("vulkan", Igpu, 32) && rank("vulkan", Gpu, 8) > rank("vulkan", Gpu, 6));
        assert!(rank("cpu", Cpu, 64).is_none() && rank("vulkan", Cpu, 64).is_none() && vulkan_card(vec![]).is_none());
        assert!(device_of("npu").unwrap_err().to_string().contains("неизвестно"));
    }

    #[test]
    fn words_open_on_a_space_and_end_on_a_letter() {
        let t = [("▁При", 0.0, 0.04), ("вет", 0.2, 0.24), (",", 0.9, 0.94), (" ", 1.0, 1.04), ("5", 1.04, 1.08),
                 (" мир", 1.2, 1.24), (".", 1.6, 1.64), (" ", 1.7, 1.74)];
        let got: Vec<_> = token_words(t.into_iter()).into_iter().map(|w| (w.text, w.start, w.end)).collect();
        assert_eq!(got, [(" Привет,".into(), 0.0, 0.24), (" 5".into(), 1.0, 1.08), (" мир.".into(), 1.2, 1.24)]);
    }
}
