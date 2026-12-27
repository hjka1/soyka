//! Всё тяжёлое и внешнее, что нужно программе: модели, ffmpeg, микрофон, сеть. Собрано за одним интерфейсом, чтобы тесты
//! проверяли очередь, распознавание и окно без моделей, звука и интернета (поддельное – в testing.rs).
use std::path::{Path, PathBuf};
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};

use anyhow::{bail, Result};

use crate::chunks::Span;
use crate::pipeline::{Options, Report, Stop};
use crate::recorder::Devices;
use crate::session::{self, Listen};
use crate::speakers::{self, Ask, Roles};
use crate::{asr, audio, chunks, cpu, models, net, recorder, whisper, Segment, Src, Word};

/// Модель текста, загруженная в память.
pub trait Engine: Send {
    /// Новая запись. detected – язык, который модель определила до остановки.
    fn start(&mut self, lang: &str, detected: Option<&str>);
    /// Кусок записи -> фразы со временем записи; None – остановили посреди куска.
    fn recognize(&mut self, samples: &[f32], lo: f64, hi: f64, stop: &Stop) -> Result<Option<Vec<Segment>>>;
    /// Язык, который модель определила сама.
    fn detected(&self) -> Option<String> {
        None
    }
}

pub type Pair = (Vec<f32>, Vec<f32>); // микрофон и звук компьютера

pub trait Tools: Send + Sync {
    fn engine(&self, o: &Options, models: &Path) -> Result<Box<dyn Engine>>;
    /// Есть ли видеокарта, на которой можно распознавать.
    fn card(&self) -> bool;
    /// Длина записи в секундах; None – не узнать.
    fn duration(&self, rec: &Path) -> Option<f64>;
    /// Звук записи целиком.
    fn sound(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<Vec<f32>>;
    /// Рисунок громкости записи (audio::shape).
    fn wave(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<String>;
    /// Отдельные дорожки записи диктофона; None – обычная запись.
    fn pair(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<Option<Pair>>;
    /// Дорожки диктофона – в один файл.
    fn mix(&self, parts: &[PathBuf], out: &Path, both: bool) -> Result<()>;
    /// Где в записи речь; None – остановили.
    fn speech(&self, samples: &[f32], models: &Path, tick: &mut dyn FnMut(f64) -> bool) -> Result<Option<Vec<Span>>>;
    fn roles(&self, samples: &[f32], words: &[(Word, Option<Src>)], ask: Ask, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Roles>;
    /// Отпечаток голоса по каждому набору отрезков; None – речи мало.
    fn prints(&self, samples: &[f32], spans: &[Vec<Span>], models: &Path, threads: usize) -> Result<Vec<Option<Vec<f32>>>>;
    /// Модели текста на ходу.
    fn listener(&self, models: &Path, threads: usize) -> Result<Arc<dyn Listen>>;
    /// Подключённые микрофоны или динамики.
    fn devices(&self, src: Src) -> Result<Devices>;
    /// Читать устройство (пусто – то, что по умолчанию в Windows), пока не скажут stop.
    fn capture(&self, src: Src, id: &str, stop: &AtomicBool, opened: &mut dyn FnMut(), put: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()>;
    /// Скачать недостающие файлы модели; false – отменили.
    fn fetch(&self, key: &str, models: &Path, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool>;
    /// Текст по адресу.
    fn page(&self, url: &str) -> Result<String>;
    /// Скачать файл; на место он встаёт, только если check его принял. false – отменили.
    fn save(&self, url: &str, dst: &Path, check: &dyn Fn(&Path) -> Result<bool>, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool>;
    /// Программа поставлена установщиком, а не собрана здесь: её можно обновить.
    fn installed(&self) -> bool;
}

/// Настоящее.
pub struct Real;

impl Engine for asr::Recognizer {
    fn start(&mut self, lang: &str, _: Option<&str>) {
        self.lang = (lang != "auto").then(|| lang.into());
    }
    fn recognize(&mut self, samples: &[f32], lo: f64, hi: f64, _: &Stop) -> Result<Option<Vec<Segment>>> {
        self.recognize_at(samples, lo, hi).map(Some)
    }
}

impl Engine for whisper::Engine {
    fn start(&mut self, lang: &str, detected: Option<&str>) {
        self.start(lang, detected);
    }
    fn recognize(&mut self, samples: &[f32], lo: f64, hi: f64, stop: &Stop) -> Result<Option<Vec<Segment>>> {
        self.recognize_at(samples, lo, hi, stop)
    }
    fn detected(&self) -> Option<String> {
        self.lang().map(String::from)
    }
}

impl Tools for Real {
    fn engine(&self, o: &Options, models: &Path) -> Result<Box<dyn Engine>> {
        let threads = o.threads as i32;
        let Some(m) = models::get(&o.tag()) else { bail!("Модели «{}» нет в этой версии: выберите другую", o.tag()) };
        if m.asr != models::WHISPER {
            return Ok(Box::new(asr::Recognizer::load(&m.file(models), &o.device, threads)?));
        }
        let card = asr::device_of(&o.device)?;
        let card = (o.device != "cpu").then_some(card.description.as_str());
        Ok(Box::new(whisper::Engine::load(&m.file(models), card, cpu::wide(o.threads) as i32)?))
    }

    fn card(&self) -> bool {
        asr::device_of("vulkan").is_ok()
    }

    fn duration(&self, rec: &Path) -> Option<f64> {
        audio::duration(rec)
    }

    fn sound(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<Vec<f32>> {
        // сведённая дорожка записи диктофона – первая, но ffmpeg сам мог бы взять другую
        audio::read(rec, audio::tracks(rec, cancel)?.map(|t| t[0]), cancel)
    }

    fn wave(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<String> {
        audio::wave(rec, audio::tracks(rec, cancel)?.map(|t| t[0]), cancel)
    }

    fn pair(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<Option<Pair>> {
        let Some([_, mic, sys]) = audio::tracks(rec, cancel)? else { return Ok(None) };
        Ok(Some((audio::read(rec, Some(mic), cancel)?, audio::read(rec, Some(sys), cancel)?)))
    }

    fn mix(&self, parts: &[PathBuf], out: &Path, both: bool) -> Result<()> {
        audio::mix(parts, out, both)
    }

    fn speech(&self, samples: &[f32], models: &Path, tick: &mut dyn FnMut(f64) -> bool) -> Result<Option<Vec<Span>>> {
        chunks::speech_spans(samples, models, tick)
    }

    fn roles(&self, samples: &[f32], words: &[(Word, Option<Src>)], ask: Ask, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Roles> {
        speakers::run(samples, words, ask, report, stop)
    }

    fn prints(&self, samples: &[f32], spans: &[Vec<Span>], models: &Path, threads: usize) -> Result<Vec<Option<Vec<f32>>>> {
        let ext = speakers::extractor(models, threads as i32)?;
        spans.iter().map(|s| speakers::span_embedding(&ext, samples, s.clone())).collect()
    }

    fn listener(&self, models: &Path, threads: usize) -> Result<Arc<dyn Listen>> {
        Ok(Arc::new(Arc::new(Mutex::new(session::Engine::load(models, threads)?))))
    }

    fn devices(&self, src: Src) -> Result<Devices> {
        recorder::devices(src)
    }

    fn capture(&self, src: Src, id: &str, stop: &AtomicBool, opened: &mut dyn FnMut(), put: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
        recorder::capture(src, id, stop, opened, put)
    }

    fn fetch(&self, key: &str, models: &Path, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
        models::fetch(key, models, tick)
    }

    fn page(&self, url: &str) -> Result<String> {
        Ok(net::agent(url)?.get(url).call()?.into_string()?)
    }

    fn save(&self, url: &str, dst: &Path, check: &dyn Fn(&Path) -> Result<bool>, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
        models::download(url, dst, check, tick)
    }

    fn installed(&self) -> bool {
        std::env::current_exe().is_ok_and(|p| p.with_file_name("uninstall.exe").exists())
    }
}
