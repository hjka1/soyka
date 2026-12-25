//! Сеанс текста на ходу (Live в live.py): звук диктофона -> фразы, пока идёт запись. Каждый источник режется на фразы своим
//! детектором речи: начатая переспрашивается раз в секунду – черновик, на паузе закрепляется. Фраза микрофона, повторяющая
//! звук компьютера, – эхо динамиков, она выбрасывается. Всё тяжёлое – в одном своём потоке.
use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use serde_json::{json, Value};
use sherpa_onnx::{SileroVadModelConfig, VadModelConfig, VoiceActivityDetector};

use crate::queue::Emit;
use crate::voices::{Voices, ME};
use crate::{asr, cpu, live, models, places, results, round, speakers, Segment, Src, Word, SR};

pub const SR_IN: usize = 48000; // диктофон
const MAX_PHRASE: f32 = 12.0; // с: дольше фраза режется
const MIN_SILENCE: f64 = 0.5; // с: пауза, после которой фраза закрепляется
const PAD: usize = SR / 5; // поля вокруг фразы для распознавания
const PARTIAL_EVERY: Duration = Duration::from_secs(1);
const MIN_PARTIAL: usize = SR * 6 / 10; // черновик – когда речи набралось хоть столько
const KEEP: usize = SR * 40; // сколько звука держать на источник
const ECHO_SHARE: f64 = 0.6; // доля слов фразы микрофона, найденных в звуке компьютера того же времени
const ECHO_WAIT: Duration = Duration::from_secs(3);
const MIN_VOICE: usize = SR * 3 / 2; // короче – голос не определяется
const MAX_BACKLOG: usize = 600; // кусков по 100 мс (~30 с двух источников): больше – не успевает
const LAGGING: &str = "Текст на ходу не успевает за записью и выключен, запись продолжается";
const WINDOW: usize = 512;

/// Загруженные модели: одни на все сеансы.
pub struct Engine {
    pub(crate) recognize: Box<dyn FnMut(&[f32]) -> Result<Vec<Segment>> + Send>,
    pub(crate) voice: Option<Voiceprint>, // модели разметки скачаны – подписи по голосу
    pub(crate) detector: Box<dyn Fn() -> Result<Box<dyn Detector>> + Send>, // каждому источнику – свой
}

type Voiceprint = Box<dyn Fn(&[f32]) -> Result<Vec<f32>> + Send>;

/// Детектор речи: где в звуке фразы.
pub(crate) trait Detector {
    fn hear(&mut self, window: &[f32]);
    fn speaking(&self) -> bool;
    /// Следующая закончившаяся фраза в отсчётах.
    fn phrase(&mut self) -> Option<(usize, usize)>;
    /// Звука больше не будет: начатая фраза закончилась.
    fn end(&mut self);
}

impl Detector for VoiceActivityDetector {
    fn hear(&mut self, window: &[f32]) {
        self.accept_waveform(window);
    }
    fn speaking(&self) -> bool {
        self.detected()
    }
    fn phrase(&mut self) -> Option<(usize, usize)> {
        let s = (!self.is_empty()).then(|| self.front()).flatten()?;
        let at = (s.start() as usize, s.start() as usize + s.n() as usize);
        drop(s);
        self.pop();
        Some(at)
    }
    fn end(&mut self) {
        self.flush();
    }
}

fn detector(model: &Path) -> Result<Box<dyn Detector>> {
    let cfg = VadModelConfig {
        silero_vad: SileroVadModelConfig {
            model: Some(model.to_string_lossy().into_owned()), threshold: 0.5, min_silence_duration: MIN_SILENCE as f32, min_speech_duration: 0.15,
            max_speech_duration: MAX_PHRASE, window_size: WINDOW as i32, ..Default::default()
        },
        sample_rate: SR as i32,
        num_threads: 1,
        ..Default::default()
    };
    Ok(Box::new(VoiceActivityDetector::create(&cfg, MAX_PHRASE * 3.0).context("детектор речи не загрузился")?))
}

/// 48 -> 16 кГц кусками: фильтр (окно Хэмминга, срез 7,2 кГц) и каждый третий отсчёт; хвост переходит от куска к куску.
struct Resampler {
    h: Vec<f32>,
    tail: Vec<f32>,
    phase: usize,
}

impl Resampler {
    fn new() -> Self {
        const TAPS: usize = 97;
        let cut = 7200.0 / SR_IN as f64;
        let h: Vec<f64> = (0..TAPS).map(|i| {
            let n = i as f64 - (TAPS - 1) as f64 / 2.0;
            let x = std::f64::consts::PI * 2.0 * cut * n;
            let sinc = if n == 0.0 { 1.0 } else { x.sin() / x };
            2.0 * cut * sinc * (0.54 - 0.46 * (2.0 * std::f64::consts::PI * i as f64 / (TAPS - 1) as f64).cos())
        }).collect();
        let sum: f64 = h.iter().sum();
        Self { h: h.into_iter().map(|v| (v / sum) as f32).collect(), tail: vec![0.0; TAPS - 1], phase: 0 }
    }

    fn run(&mut self, x: &[f32]) -> Vec<f32> {
        self.tail.extend_from_slice(x);
        let n = self.tail.len() + 1 - self.h.len();
        let out = (self.phase..n).step_by(3).map(|i| self.tail[i..].iter().zip(&self.h).map(|(a, b)| a * b).sum()).collect();
        self.phase = (self.phase + 3 - n % 3) % 3;
        self.tail.drain(..n);
        out
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Phrase {
    pub src: Src,
    pub start: f64, // с от начала записи
    pub end: f64,
    pub text: String,
    pub words: Vec<Word>,
    pub voice: Option<usize>, // участник по голосу; None – по источнику
}

/// Итог сеансов одной записи: их несколько, если переключатель выключали и включали.
#[derive(Default, Clone)]
pub struct Draft {
    pub phrases: Vec<Phrase>,
    pub covered: Vec<(Src, f64, f64)>, // прослушано целиком
}

fn key(s: Src) -> &'static str {
    match s { Src::Mic => "mic", Src::Sys => "sys" }
}

impl Draft {
    /// Каждый источник прослушан от начала до sec: текст на ходу слышал всех, кто говорил.
    pub fn whole(&self, sec: f64) -> bool {
        const EDGE: f64 = 3.0; // источник открывается не сразу
        let all = |src| self.covered.iter().any(|c| c.0 == src && c.1 <= EDGE && c.2 + EDGE >= sec);
        !self.covered.is_empty() && self.covered.iter().all(|c| all(c.0))
    }

    fn json(&self, voices: Value) -> Value {
        let (mut covered, mut phrases) = (self.covered.clone(), self.phrases.iter().collect::<Vec<_>>());
        covered.sort_by(|a, b| a.1.total_cmp(&b.1));
        phrases.sort_by(|a, b| a.start.total_cmp(&b.start));
        json!({"version": 1, "model": asr::TAG, "covered": covered.iter().map(|c| json!([key(c.0), round(c.1, 3), round(c.2, 3)])).collect::<Vec<_>>(), "voices": voices,
               "phrases": phrases.iter().map(|p| json!({"src": key(p.src), "start": round(p.start, 3), "end": round(p.end, 3), "text": p.text, "voice": p.voice,
                   "words": p.words.iter().map(|w| json!({"s": round(w.start, 3), "e": round(w.end, 3), "w": w.text})).collect::<Vec<_>>()})).collect::<Vec<_>>()})
    }
}

/// К какому файлу записи относится .live.json: записывается после её сохранения.
pub fn stamp(recording: &Path) {
    let p = results::recording_file(recording, results::LIVE_DATA);
    let mark = || -> Option<()> {
        let mut d: Value = serde_json::from_str(&std::fs::read_to_string(&p).ok()?).ok()?;
        let (size, mtime) = live::fingerprint(recording)?;
        d["media"] = json!({"size": size, "mtime": mtime});
        places::write_whole(&p, &places::json_line(&d)).ok()
    };
    mark();
}

fn words(text: &str) -> Vec<String> {
    text.to_lowercase().split(|c: char| !(c.is_alphanumeric() || c == '_')).filter(|w| !w.is_empty()).map(String::from).collect()
}

/// Сколько слов a нашлось в b в том же порядке (difflib.SequenceMatcher: самый длинный общий кусок, потом слева и справа от него).
fn matched(a: &[String], b: &[String]) -> usize {
    let (mut size, mut at, mut row) = (0, (0, 0), vec![0; b.len() + 1]);
    for (i, x) in a.iter().enumerate() {
        let mut next = vec![0; b.len() + 1];
        for (j, _) in b.iter().enumerate().filter(|(_, y)| *y == x) {
            next[j + 1] = row[j] + 1;
            if next[j + 1] > size {
                size = next[j + 1];
                at = (i + 1 - size, j + 1 - size);
            }
        }
        row = next;
    }
    if size == 0 { 0 } else { size + matched(&a[..at.0], &b[..at.1]) + matched(&a[at.0 + size..], &b[at.1 + size..]) }
}

/// Фраза микрофона повторяет звук компьютера того же времени: динамики без наушников.
fn is_echo(start: f64, end: f64, text: &str, others: &[(f64, f64, &str)]) -> bool {
    let near: Vec<String> = others.iter().filter(|p| p.0 < end + 1.0 && p.1 > start - 1.0).flat_map(|p| words(p.2)).collect();
    let own = words(text);
    !own.is_empty() && matched(&own, &near) as f64 / own.len() as f64 >= ECHO_SHARE
}

/// Звук одного источника в 16 кГц: детектор речи, начатая фраза, хвост звука для распознавания.
struct Source {
    src: Src,
    from: f64, // с какого места записи источник прослушан
    t0: f64, // где в записи первый отсчёт источника; после долгой тишины – где она кончилась
    next: usize, // какой отсчёт диктофона ждём
    vad: Box<dyn Detector>,
    resample: Resampler,
    audio: Vec<f32>,
    base: usize,                // номер отсчёта audio[0]
    fed: usize,                 // сколько отдано детектору
    speech_from: Option<usize>, // где примерно началась начатая фраза
    closed_to: usize,           // конец последней закреплённой фразы
    kept_to: usize,             // до куда фразы распознаны и сохранены
    next_partial: Instant,
    partial: String,
}

impl Source {
    fn new(src: Src, vad: Box<dyn Detector>, pos: usize) -> Self {
        let t0 = pos as f64 / SR_IN as f64;
        Self { src, from: t0, t0, next: pos, vad, resample: Resampler::new(), audio: vec![], base: 0, fed: 0, speech_from: None, closed_to: 0, kept_to: 0,
                  next_partial: Instant::now(), partial: String::new() }
    }

    fn t(&self, sample: usize) -> f64 {
        self.t0 + sample as f64 / SR as f64
    }

    fn clip(&self, lo: usize, hi: usize) -> &[f32] {
        let (lo, hi) = (lo.max(self.base), hi.min(self.base + self.audio.len()));
        if hi > lo { &self.audio[lo - self.base..hi - self.base] } else { &[] }
    }

    /// Звук 48 кГц -> закончившиеся фразы в отсчётах источника.
    fn push(&mut self, block: &[f32]) -> Vec<(usize, usize)> {
        self.audio.extend(self.resample.run(block));
        let mut done = vec![];
        while self.fed + WINDOW <= self.base + self.audio.len() {
            let at = self.fed - self.base;
            self.vad.hear(&self.audio[at..at + WINDOW]);
            self.fed += WINDOW;
            done.extend(self.drain());
            if !self.vad.speaking() {
                self.speech_from = None;
            } else if self.speech_from.is_none() { // детектор замечает речь с опозданием: начало – раньше
                self.speech_from = Some(self.closed_to.max(self.fed.saturating_sub(MIN_PARTIAL)));
            }
        }
        done
    }

    /// Забыть старый звук: после распознавания законченных фраз.
    fn forget(&mut self) {
        let extra = self.audio.len().saturating_sub(KEEP).min(self.fed - self.base);
        self.audio.drain(..extra);
        self.base += extra;
    }

    fn drain(&mut self) -> Vec<(usize, usize)> {
        let out: Vec<_> = std::iter::from_fn(|| self.vad.phrase()).collect();
        if let Some(last) = out.last() {
            self.closed_to = last.1;
            self.speech_from = self.vad.speaking().then_some(self.closed_to);
        }
        out
    }
}

impl Engine {
    /// Всегда на процессоре: на коротких фразах он быстрее встроенной видеокарты (замер – в live.py).
    pub fn load(d: &Path, threads: usize) -> Result<Self> {
        let ext = if models::downloaded(models::ROLES, d) {
            speakers::extractor(d, 2).map_err(|e| crate::journal::write(&format!("ОШИБКА, текст на ходу без подписей по голосу: {e:#}"))).ok()
        } else {
            None
        };
        let mut asr = asr::Recognizer::load(&models::gigaam().file(d), "cpu", threads as i32)?;
        let vad = d.join("vad").join("silero_vad.onnx");
        Ok(Self {
            recognize: Box::new(move |x| asr.recognize(x)),
            voice: ext.map(|ext| Box::new(move |x: &[f32]| speakers::embed(&ext, x)) as Voiceprint),
            detector: Box::new(move || detector(&vad)),
        })
    }
}

/// Загруженные модели текста на ходу; в тестах – поддельные.
pub trait Listen: Send + Sync {
    fn start(&self, setup: Setup) -> Live;
    /// Умеют ли подписывать по голосу.
    fn by_voice(&self) -> bool;
}

impl Listen for Arc<Mutex<Engine>> {
    fn start(&self, setup: Setup) -> Live {
        Live::start(self.clone(), setup)
    }
    fn by_voice(&self) -> bool {
        self.lock().unwrap_or_else(|e| e.into_inner()).voice.is_some()
    }
}

/// Что и как подписывать в сеансе.
pub struct Setup {
    pub emit: Emit,
    pub recording: PathBuf, // рядом пишутся .live.txt и .live.json
    pub me: String,
    pub call: bool, // пишутся оба источника: микрофон – пользователь, по голосу – только звук компьютера
    pub prior: Draft, // прошлые сеансы той же записи
    pub voices: Option<Arc<Voices>>, // подписи по голосу
}

/// (источник, звук, номер первого отсчёта); None – сеанс закрывают.
pub(crate) type Piece = Option<(Src, Vec<f32>, usize)>;

/// Звук -> сеанс; отдельно от него: диктофон держит только этот конец.
#[derive(Clone)]
pub struct Feed {
    tx: Sender<Piece>,
    waiting: Arc<AtomicUsize>,
    broken: Arc<AtomicBool>, // сломался или не успевает: звук не копится
    emit: Emit,
}

impl Feed {
    pub(crate) fn new(emit: Emit) -> (Self, Receiver<Piece>) {
        let (tx, rx) = channel();
        (Self { tx, waiting: Default::default(), broken: Default::default(), emit }, rx)
    }

    /// Кусок звука 48 кГц; pos – номер его первого отсчёта от начала записи. Перед pos пропуск – там была тишина.
    pub fn put(&self, src: Src, block: &[f32], pos: usize) {
        if self.broken.load(Ordering::Relaxed) {
            return;
        }
        if self.waiting.load(Ordering::Relaxed) > MAX_BACKLOG && !self.broken.swap(true, Ordering::Relaxed) {
            self.tx.send(None).ok();
            (self.emit)(json!({"type": "live", "kind": "error", "text": LAGGING}));
            return;
        }
        self.waiting.fetch_add(1, Ordering::Relaxed);
        self.tx.send(Some((src, block.to_vec(), pos))).ok();
    }

    pub fn waiting(&self) -> usize {
        self.waiting.load(Ordering::Relaxed)
    }
}

pub struct Live {
    pub feed: Feed,
    pub(crate) thread: JoinHandle<Draft>,
}

impl Live {
    pub fn start(engine: Arc<Mutex<Engine>>, setup: Setup) -> Self {
        if let Some(v) = setup.voices.as_ref().filter(|_| setup.call) {
            v.call_mode();
        }
        let (feed, rx) = Feed::new(setup.emit.clone());
        let (waiting, broken) = (feed.waiting.clone(), feed.broken.clone());
        let thread = places::spawn(move || {
            cpu::full_speed();
            let mut engine = engine.lock().unwrap_or_else(|e| e.into_inner());
            let mut w = Work { finals: setup.prior.phrases.clone(), covered: setup.prior.covered.clone(), setup, sources: vec![], held: vec![], last: HashMap::new(), shown: Value::Null };
            let run = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| w.run(&mut engine, &rx, &waiting)));
            if let Err(e) = run.unwrap_or_else(|_| Err(anyhow::anyhow!("ошибка в программе"))) {
                broken.store(true, Ordering::Relaxed);
                (w.setup.emit)(json!({"type": "live", "kind": "error", "text": format!("Текст на ходу остановился: {e:#}")}));
                for s in &w.sources { // надёжно – только до последней закреплённой фразы
                    let end = w.held.iter().filter(|h| h.0.src == s.src).map(|h| h.0.start).fold(s.t(s.kept_to), f64::min);
                    if end > s.from {
                        w.covered.push((s.src, s.from, end));
                    }
                }
            }
            broken.store(true, Ordering::Relaxed);
            w.finish()
        });
        Self { feed, thread }
    }

    /// Дораспознать начатое и записать черновик. Ждёт поток до конца: модель после этого свободна.
    pub fn close(self) -> Draft {
        self.feed.tx.send(None).ok();
        self.thread.join().unwrap_or_default()
    }
}

struct Work {
    setup: Setup,
    sources: Vec<Source>,
    finals: Vec<Phrase>,
    covered: Vec<(Src, f64, f64)>,
    held: Vec<(Phrase, Option<Vec<f32>>, Instant)>, // фразы микрофона ждут проверки на эхо
    last: HashMap<Src, usize>, // короткая фраза – тому, кто говорил перед ней
    shown: Value,              // последние участники, отправленные окну
}

impl Work {
    fn run(&mut self, m: &mut Engine, rx: &Receiver<Piece>, waiting: &AtomicUsize) -> Result<()> {
        loop {
            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(Some((src, block, pos))) => {
                    let left = waiting.fetch_sub(1, Ordering::Relaxed) - 1;
                    self.take(m, src, &block, pos)?;
                    if left > 3 { // отстаём: сначала звук и закреплённые фразы, черновики потом
                        continue;
                    }
                }
                Err(RecvTimeoutError::Timeout) => {}
                Ok(None) | Err(RecvTimeoutError::Disconnected) => break,
            }
            self.partials(m)?;
            self.release(false);
        }
        for i in 0..self.sources.len() {
            self.end(m, i)?;
        }
        self.release(true);
        self.covered.extend(self.sources.iter().map(|s| (s.src, s.from, s.t(s.fed))).filter(|c| c.2 > c.1));
        Ok(())
    }

    /// Звука источника больше не будет или он прервался: дораспознать начатое.
    fn end(&mut self, m: &mut Engine, i: usize) -> Result<()> {
        self.sources[i].vad.end();
        for (lo, hi) in self.sources[i].drain() {
            self.last_words(m, i, lo, hi)?;
        }
        if !std::mem::take(&mut self.sources[i].partial).is_empty() {
            self.show(i, self.sources[i].fed, "");
        }
        Ok(())
    }

    fn at(&self, src: Src) -> Option<usize> {
        self.sources.iter().position(|s| s.src == src)
    }

    fn take(&mut self, m: &mut Engine, src: Src, block: &[f32], pos: usize) -> Result<()> {
        let i = match self.at(src) {
            Some(i) => i,
            None => {
                self.sources.push(Source::new(src, (m.detector)()?, pos));
                self.sources.len() - 1
            }
        };
        if pos > self.sources[i].next { // долгая тишина: её не слушают, дальше – как с начала
            self.end(m, i)?;
            let from = self.sources[i].from;
            self.sources[i] = Source { from, ..Source::new(src, (m.detector)()?, pos) };
        }
        self.sources[i].next = pos + block.len();
        for (lo, hi) in self.sources[i].push(block) {
            self.last_words(m, i, lo, hi)?;
        }
        self.sources[i].forget();
        Ok(())
    }

    fn text(&self, m: &mut Engine, i: usize, lo: usize, hi: usize) -> Result<(String, Vec<Word>)> {
        let s = &self.sources[i];
        let lo = lo.saturating_sub(PAD).max(s.base);
        let got = (m.recognize)(s.clip(lo, hi + PAD))?;
        let at = s.t(lo);
        let text = got.iter().map(|g| g.text.as_str()).collect::<Vec<_>>().join(" ").trim().to_string();
        Ok((text, got.into_iter().flat_map(|g| g.words).map(|w| Word { start: at + w.start, end: at + w.end, text: w.text }).collect()))
    }

    fn partials(&mut self, m: &mut Engine) -> Result<()> {
        for i in 0..self.sources.len() {
            let s = &self.sources[i];
            let (Some(from), fed) = (s.speech_from, s.fed) else { continue };
            let t = Instant::now();
            if t < s.next_partial || fed - from < MIN_PARTIAL {
                continue;
            }
            let mut text = self.text(m, i, from, fed)?.0;
            let pause = PARTIAL_EVERY.max(t.elapsed().mul_f64(1.5));
            let s = &self.sources[i];
            if s.src == Src::Mic && self.echo(s.t(from), s.t(fed), &text) {
                text.clear(); // эхо звука компьютера не показывать
            }
            let s = &mut self.sources[i];
            s.next_partial = Instant::now() + pause;
            if text != s.partial {
                s.partial = text.clone();
                self.show(i, from, &text);
            }
        }
        Ok(())
    }

    /// Фраза закончилась: распознать последний раз и закрепить.
    fn last_words(&mut self, m: &mut Engine, i: usize, lo: usize, hi: usize) -> Result<()> {
        let (text, words) = self.text(m, i, lo, hi)?;
        let s = &mut self.sources[i];
        s.partial.clear();
        s.next_partial = Instant::now();
        self.show(i, lo, "");
        let s = &self.sources[i];
        if !text.is_empty() {
            let p = Phrase { src: s.src, start: s.t(lo), end: s.t(hi), text, words, voice: None };
            let sound = s.clip(lo, hi);
            let voice = match &m.voice {
                Some(print) if self.by_voice(s.src) && sound.len() >= MIN_VOICE => Some(print(sound)?),
                _ => None,
            };
            if s.src == Src::Mic && self.at(Src::Sys).is_some() {
                self.held.push((p, voice, Instant::now())); // проверить на эхо, когда звук компьютера договорит
            } else {
                self.keep(p, voice);
            }
        }
        self.sources[i].kept_to = hi;
        Ok(())
    }

    fn by_voice(&self, src: Src) -> bool {
        self.setup.voices.is_some() && (src == Src::Sys || !self.setup.call)
    }

    fn echo(&self, start: f64, end: f64, text: &str) -> bool {
        let Some(sys) = self.at(Src::Sys).map(|i| &self.sources[i]) else { return false };
        let mut heard: Vec<(f64, f64, &str)> = self.finals.iter().filter(|p| p.src == Src::Sys).map(|p| (p.start, p.end, p.text.as_str())).collect();
        if let Some(from) = sys.speech_from.filter(|_| !sys.partial.is_empty()) {
            heard.push((sys.t(from), sys.t(sys.fed), &sys.partial));
        }
        is_echo(start, end, text, &heard)
    }

    fn release(&mut self, force: bool) {
        for (p, voice, since) in std::mem::take(&mut self.held) {
            let quiet = self.at(Src::Sys).map(|i| &self.sources[i]).is_none_or(|s| s.speech_from.is_none() && s.t(s.fed) > p.end + MIN_SILENCE);
            if !(force || quiet || since.elapsed() > ECHO_WAIT) {
                self.held.push((p, voice, since));
            } else if !self.echo(p.start, p.end, &p.text) {
                self.keep(p, voice);
            }
        }
    }

    fn keep(&mut self, mut p: Phrase, voice: Option<Vec<f32>>) {
        if let Some(v) = self.setup.voices.clone() {
            p.voice = if self.by_voice(p.src) {
                let id = voice.map(|e| v.assign(e)).or(self.last.get(&p.src).copied());
                id.inspect(|&id| { self.last.insert(p.src, id); })
            } else {
                Some(ME) // созвон: микрофон – пользователь
            };
            let now = v.panel();
            if now["rows"] != self.shown {
                self.shown = now["rows"].clone();
                (self.setup.emit)(voices_event(&v));
            }
        }
        (self.setup.emit)(json!({"type": "live", "kind": "final", "src": key(p.src), "who": self.who(&p), "voice": p.voice,
                                 "start": round(p.start, 2), "end": round(p.end, 2), "text": p.text}));
        let file = results::recording_file(&self.setup.recording, results::LIVE_TEXT);
        let add = || -> std::io::Result<()> { // не записалось сейчас – запишется целиком при закрытии
            std::fs::create_dir_all(file.parent().unwrap())?;
            std::fs::OpenOptions::new().create(true).append(true).open(&file)?.write_all(results::newlines(&self.line(&p)).as_bytes())
        };
        add().ok();
        self.finals.push(p);
    }

    /// Подпись фразы: участник по голосу, иначе источник (когда их два); в комнате, пока голос не понятен, – ничего.
    fn who(&self, p: &Phrase) -> String {
        match (&self.setup.voices, p.voice) {
            (Some(v), Some(id)) => v.label(id),
            _ => self.source_name(p.src),
        }
    }

    fn source_name(&self, src: Src) -> String {
        match src {
            Src::Sys if self.setup.call || self.setup.voices.is_some() => crate::places::word("Собеседники", "Others").into(),
            Src::Mic if self.setup.call => self.setup.me.clone(),
            _ => String::new(),
        }
    }

    /// Черновик начатой фразы; пустой – убрать.
    fn show(&self, i: usize, from: usize, text: &str) {
        let s = &self.sources[i];
        let who = if self.by_voice(s.src) { String::new() } else { self.source_name(s.src) };
        (self.setup.emit)(json!({"type": "live", "kind": "partial", "src": key(s.src), "who": who, "start": round(s.t(from), 2), "text": text}));
    }

    fn line(&self, p: &Phrase) -> String {
        let who = self.who(p);
        format!("[{}] {}{}\n", results::ts(p.start, false), if who.is_empty() { who } else { who + ": " }, p.text)
    }

    /// Черновой текст – по порядку времени, рядом – фразы со временем слов для очереди.
    fn finish(self) -> Draft {
        let draft = Draft { phrases: self.finals.clone(), covered: self.covered.clone() };
        let mut lines: Vec<&Phrase> = draft.phrases.iter().collect();
        lines.sort_by(|a, b| a.start.total_cmp(&b.start));
        let file = |kind| results::recording_file(&self.setup.recording, kind);
        if !lines.is_empty() {
            results::write(&file(results::LIVE_TEXT), &lines.iter().map(|p| self.line(p)).collect::<String>()).ok();
        }
        if !draft.covered.is_empty() {
            let voices = self.setup.voices.as_ref().map_or(json!({}), |v| v.table());
            places::write_whole(&file(results::LIVE_DATA), &places::json_line(&draft.json(voices))).ok();
        }
        draft
    }
}

/// Участники и подписи всех номеров – окну: после фразы и после правки участников.
pub fn voices_event(v: &Voices) -> Value {
    let mut e = v.panel();
    (e["type"], e["kind"]) = (json!("live"), json!("voices"));
    e
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn echo_is_the_same_words_at_the_same_time() {
        let sys = [(10.0, 14.0, "давайте начнём нашу встречу, коллеги"), (30.0, 31.0, "да")];
        assert!(is_echo(10.5, 14.5, "Давайте начнём встречу", &sys));
        assert!(!is_echo(20.0, 22.0, "Давайте начнём встречу", &sys)); // в другое время – сказал сам
        assert!(!is_echo(10.5, 14.5, "Подождите меня, давайте позже", &sys));
        assert!(!is_echo(10.0, 11.0, "…", &sys));
    }

    #[test]
    fn resampling_in_pieces_is_seamless() {
        let x: Vec<f32> = (0..4801).map(|i| (i as f32 * 0.05).sin()).collect();
        let whole = Resampler::new().run(&x);
        let mut r = Resampler::new();
        let parts: Vec<f32> = [&x[..7], &x[7..1000], &x[1000..1001], &x[1001..]].iter().flat_map(|p| r.run(p)).collect();
        assert_eq!((whole.len(), whole == parts), (1601, true));
        assert!((whole[1000] - x[3000 - 48]).abs() < 0.01); // сам звук прежний, задержка – полфильтра
    }
}
