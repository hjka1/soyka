//! Whisper: свой движок на ggml, процессор и любая видеокарта с Vulkan.
//!
//! listen.rs – звук в слова; mel.rs – спектрограмма; model.rs – файл модели; net.rs – сеть; search.rs – выбор ответа;
//! align.rs – время слов; vocab.rs – словарь; ggml.rs – вычисления; sys.rs – функции ggml.
use std::path::Path;

use anyhow::{Context, Result};

use crate::pipeline::Stop;
use crate::{asr, chunks, cpu, Segment};

mod align;
mod ggml;
mod listen;
mod mel;
mod model;
mod net;
mod search;
mod sys;
mod vocab;

const SURE: f64 = 5.0; // секунд речи, чтобы запомнить язык на всю запись
const MIN_SAMPLES: usize = 1600; // 0,1 с

pub struct Engine {
    whisper: listen::Whisper,
    lang: Option<String>, // язык записи: заданный или определённый по первому длинному куску с речью
}

impl Engine {
    /// card – название видеокарты; None – процессор.
    pub fn load(file: &Path, card: Option<&str>, threads: i32) -> Result<Self> {
        asr::start_ggml()?;
        let card = card.map(|name| {
            let cards = ggml::cards();
            let found = cards.iter().find(|c| c.name == name).or_else(|| cards.iter().find(|c| c.discrete)).or(cards.first());
            found.map(|c| c.index).context("Whisper: видеокарта не найдена, выберите устройство «Процессор»")
        }).transpose()?;
        let whisper = listen::Whisper::load(file, card, threads).with_context(|| format!("модель не загрузилась: {}", file.display()))?;
        Ok(Self { whisper, lang: None })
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
        let _fast = cpu::FullSpeed::new();
        let Some(heard) = self.whisper.listen(part, self.lang.as_deref(), &|| stop.requested()).context("Whisper")? else { return Ok(None) };
        if self.lang.is_none() && hi - lo >= SURE && !heard.words.is_empty() { // по кашлю или одному слову языка не понять
            self.lang = Some(heard.lang);
        }
        Ok(Some(asr::shifted(chunks::to_segments(heard.words), lo)))
    }
}
