//! Диктофон (recorder.py): микрофон и звук компьютера, каждый – своей дорожкой рядом с будущим файлом; по «Стоп» ffmpeg
//! сводит их в .m4a. Источники открыты всю запись, кнопка только приглушает свой, поэтому файл не рвётся. Программа упала
//! посреди записи – дорожки (.part.wav) остаются.
use std::fs::File;
use std::io::BufWriter;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::channel;
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Value};

use crate::session::SR_IN as SR;
use crate::tools::{Real, Tools};
use crate::{places, Src};

const SOURCES: [(Src, &str); 2] = [(Src::Mic, "mic"), (Src::Sys, "sys")];
const HEARD: f32 = 0.01; // пик (−40 дБ): источник действительно звучал, а не только был включён
const LAG: usize = SR; // звук компьютера, отставший от часов записи больше этого, дополняется тишиной
const LONG: usize = 5 * SR; // такую тишину текст на ходу не слушает, а узнаёт, до какого места она была
const BLOCK: usize = SR / 10;

/// Копия записанного: (источник, звук, номер первого отсчёта). Пустой звук – до этого отсчёта была тишина. Для текста на ходу.
pub type Tap = Arc<dyn Fn(Src, &[f32], usize) + Send + Sync>;

struct Track {
    src: Src,
    path: PathBuf,
    file: hound::WavWriter<BufWriter<File>>,
    t0: Instant,
    tap: Option<Tap>,
    on: bool,
    peak: f32,  // самый громкий звук: звучал ли источник вообще
    level: f32, // пик последнего куска, для индикатора
    written: usize,
    saved: usize, // столько отсчётов уже учтено в заголовке файла
    error: String,
}

impl Track {
    fn new(src: Src, path: PathBuf, t0: Instant, on: bool, tap: Option<Tap>) -> Result<Self> {
        let spec = hound::WavSpec { channels: 1, sample_rate: SR as u32, bits_per_sample: 16, sample_format: hound::SampleFormat::Int };
        let file = hound::WavWriter::create(&path, spec)?;
        Ok(Self { src, path, file, t0, tap, on, peak: 0.0, level: 0.0, written: 0, saved: 0, error: String::new() })
    }

    /// Кусок звука. Первый – туда, где он прозвучал: устройства открываются не сразу и по-разному. Дальше тишиной дополняется
    /// только звук компьютера: у микрофона часы чуть расходятся с системными, и вставки резали бы речь.
    fn put(&mut self, chunk: &[f32]) -> Result<()> {
        let behind = ((self.t0.elapsed().as_secs_f64() * SR as f64) as usize).saturating_sub(chunk.len() + self.written);
        if behind > 0 && (self.written == 0 || self.src == Src::Sys && behind > LAG) {
            self.silence(behind)?;
        }
        self.level = if self.on { chunk.iter().fold(0.0, |m, v| v.abs().max(m)) } else { 0.0 };
        self.peak = self.peak.max(self.level);
        if self.on { self.write(chunk) } else { self.silence(chunk.len()) }
    }

    /// Тишина – по кускам: отвалившийся в начале встречи микрофон или уснувший ноутбук – это часы тишины, в памяти им не место.
    fn silence(&mut self, mut n: usize) -> Result<()> {
        let tap = if n > LONG { self.tap.take() } else { None };
        let src = self.src;
        let mark = |at: usize| tap.iter().for_each(|t| t(src, &[], at));
        mark(self.written);
        let mut written = Ok(());
        while n > 0 && written.is_ok() {
            let part = n.min(SR);
            written = self.write(&vec![0.0; part]);
            n -= part;
        }
        mark(self.written);
        if tap.is_some() {
            self.tap = tap;
        }
        written
    }

    fn write(&mut self, a: &[f32]) -> Result<()> {
        let a: Vec<f32> = a.iter().map(|v| v.clamp(-1.0, 1.0)).collect();
        for v in &a {
            self.file.write_sample((v * 32767.0).round() as i16)?;
        }
        if let Some(tap) = &self.tap {
            tap(self.src, &a, self.written);
        }
        self.written += a.len();
        if self.written - self.saved > SR { // раз в секунду: после сбоя файл откроется
            self.file.flush()?;
            self.saved = self.written;
        }
        Ok(())
    }
}

type Shared = Arc<Mutex<Track>>;

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Поток, который читает устройство в дорожку.
struct Input {
    stop: Arc<AtomicBool>,
    thread: JoinHandle<()>,
}

impl Input {
    fn open(tools: Arc<dyn Tools>, track: Shared) -> Result<Self> {
        let stop = Arc::new(AtomicBool::new(false));
        let (tx, rx) = channel();
        let (s, src) = (stop.clone(), lock(&track).src);
        let thread = places::spawn(move || {
            let mut opened = false;
            let r = tools.capture(src, &s, &mut || { opened = true; tx.send(Ok(())).ok(); }, &mut |chunk| lock(&track).put(chunk));
            if let Err(e) = r {
                if opened { // устройство пропало посреди записи: сменили динамики, вынули наушники
                    let mut t = lock(&track);
                    (t.error, t.level) = (format!("{e:#}"), 0.0);
                    crate::journal::write(&format!("ОШИБКА, {} пропал посреди записи: {e:#}", source(src)));
                } else {
                    tx.send(Err(e)).ok();
                }
            }
        });
        let opened = rx.recv_timeout(Duration::from_secs(5)).unwrap_or_else(|_| Err(anyhow!("устройство не отвечает")));
        if opened.is_err() { // откроется позже – писать ему уже некуда
            stop.store(true, Ordering::Relaxed);
        }
        opened.map(|_| Self { stop, thread })
    }

    fn close(self) {
        self.stop.store(true, Ordering::Relaxed);
        let t = Instant::now();
        while !self.thread.is_finished() && t.elapsed() < Duration::from_secs(3) { // зависшее устройство запись не держит
            std::thread::sleep(Duration::from_millis(5));
        }
    }
}

/// Микрофон по умолчанию или то, что играет в динамиках по умолчанию (loopback). Windows сама приводит звук к 48 кГц моно.
#[cfg(windows)]
pub fn capture(src: Src, stop: &AtomicBool, opened: &mut dyn FnMut(), put: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
    use wasapi::*;
    use windows_sys::Win32::System::Threading::{GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_HIGHEST};
    // распознавание занимает быстрые ядра целиком: звук не должен ждать его и теряться
    unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST) };
    crate::cpu::full_speed();
    initialize_mta().ok()?;
    let mut client = device(src)?.get_iaudioclient()?;
    let format = WaveFormat::new(32, 32, SampleType::Float, SR, 1, None);
    client.initialize_client(&format, Direction::Capture, StreamMode::PollingShared { autoconvert: true, buffer_duration_hns: 5_000_000 }, None)?;
    let input = client.get_audiocaptureclient()?;
    if stop.load(Ordering::Relaxed) {
        return Ok(());
    }
    client.start_stream()?;
    opened();
    let (mut bytes, mut heard) = (vec![0u8; 4 * SR], Instant::now()); // до какого времени звук уже есть
    let mut chunk: Vec<f32> = vec![];
    while !stop.load(Ordering::Relaxed) {
        while input.get_next_packet_size()?.unwrap_or(0) > 0 {
            let (n, _) = input.read_from_device(&mut bytes)?;
            chunk.extend(bytes[..n as usize * 4].chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])));
            heard = Instant::now();
        }
        // ничего не играет – Windows данных не шлёт: тишина, чтобы текст на ходу не ждал
        let quiet = heard.elapsed();
        if src == Src::Sys && quiet > Duration::from_millis(200) {
            chunk.resize(chunk.len() + (quiet.as_secs_f64() * SR as f64) as usize, 0.0);
            heard = Instant::now();
        }
        while chunk.len() >= BLOCK {
            put(&chunk[..BLOCK])?;
            chunk.drain(..BLOCK);
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    if chunk.is_empty() { Ok(()) } else { put(&chunk) }
}

#[cfg(windows)]
fn device(src: Src) -> Result<wasapi::Device> {
    use wasapi::*;
    let way = match src { Src::Mic => Direction::Capture, Src::Sys => Direction::Render };
    DeviceEnumerator::new()?.get_default_device(way).with_context(|| match src { Src::Mic => "микрофон не найден", Src::Sys => "динамики не найдены" })
}

#[cfg(not(windows))]
pub fn capture(_: Src, _: &AtomicBool, _: &mut dyn FnMut(), _: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
    bail!("диктофон пишет только в Windows")
}

fn source(src: Src) -> &'static str {
    match src { Src::Mic => "микрофон", Src::Sys => "звук компьютера" }
}

/// Что можно записать на этом компьютере: {"mic": "" или почему нет, "sys": …}.
pub fn available() -> Value {
    #[cfg(windows)]
    let why = |src| std::thread::spawn(move || { // свой поток: COM окна – другого вида
        wasapi::initialize_mta().ok().map_err(anyhow::Error::from).and_then(|_| device(src)).map_or_else(|e| format!("{e:#}"), |_| String::new())
    }).join().unwrap_or_default();
    #[cfg(not(windows))]
    let why = |_| "диктофон пишет только в Windows".to_string();
    json!({"mic": why(Src::Mic), "sys": why(Src::Sys)})
}

/// «Диктофон 2026-12-05 14-30\Диктофон 2026-12-05 14-30.m4a»; такая папка уже есть – « (2)».
fn new_name(folder: &Path) -> PathBuf {
    let base = format!("{} {}", crate::places::word("Диктофон", "Recording"), chrono::Local::now().format("%Y-%m-%d %H-%M"));
    let stem = (1..).map(|n| if n == 1 { base.clone() } else { format!("{base} ({n})") }).find(|s| !folder.join(s).exists()).unwrap();
    folder.join(&stem).join(format!("{stem}.m4a"))
}

struct Take {
    path: PathBuf,
    t0: Instant,
    tracks: Vec<(Shared, Input)>,
    missing: Vec<(&'static str, String)>, // источник -> почему не открылся
}

struct State {
    on: [bool; 2], // кнопки: помнятся и между записями
    take: Option<Take>,
    tap: Option<Tap>,
}

/// Одна запись за раз.
pub struct Recorder {
    state: Mutex<State>,
    tools: Arc<dyn Tools>,
}

impl Default for Recorder {
    fn default() -> Self {
        Self::new(Arc::new(Real))
    }
}

impl Recorder {
    pub fn new(tools: Arc<dyn Tools>) -> Self {
        Self { state: Mutex::new(State { on: [true; 2], take: None, tap: None }), tools }
    }

    /// Куда отдавать копию звука; можно и посреди записи.
    pub fn set_tap(&self, tap: Option<Tap>) {
        let mut s = lock(&self.state);
        for (t, _) in s.take.iter().flat_map(|t| &t.tracks) {
            lock(t).tap = tap.clone();
        }
        s.tap = tap;
    }

    pub fn recording(&self) -> bool {
        lock(&self.state).take.is_some()
    }

    /// -> путь будущего файла.
    pub fn start(&self, folder: &Path) -> Result<PathBuf> {
        let mut s = lock(&self.state);
        if s.take.is_some() {
            bail!("Запись уже идёт");
        }
        if s.on == [false; 2] {
            bail!("Включите хотя бы один источник");
        }
        let path = new_name(folder);
        std::fs::create_dir_all(path.parent().unwrap())?;
        let mut take = Take { path: path.clone(), t0: Instant::now(), tracks: vec![], missing: vec![] };
        for (i, (src, name)) in SOURCES.into_iter().enumerate() {
            let part = path.with_file_name(format!("{}.{name}.part.wav", crate::results::stem(&path)));
            let open = || -> Result<_> {
                let t = Arc::new(Mutex::new(Track::new(src, part.clone(), take.t0, s.on[i], s.tap.clone())?));
                Ok((t.clone(), Input::open(self.tools.clone(), t)?))
            };
            match open() {
                Ok(t) => take.tracks.push(t),
                Err(e) => { // нет устройства: пишем остальное
                    std::fs::remove_file(&part).ok();
                    crate::journal::write(&format!("ОШИБКА, {} не открылся: {e:#}", source(src)));
                    take.missing.push((name, format!("{e:#}")));
                }
            }
        }
        if take.tracks.is_empty() {
            std::fs::remove_dir(path.parent().unwrap()).ok(); // пустая
            bail!("Не открылся ни один источник: {}", take.missing.iter().map(|m| m.1.as_str()).collect::<Vec<_>>().join("; "));
        }
        s.take = Some(take);
        Ok(path)
    }

    pub fn set_source(&self, name: &str, on: bool) {
        let mut s = lock(&self.state);
        if let Some(i) = SOURCES.iter().position(|x| x.1 == name) {
            s.on[i] = on;
            for (t, _) in s.take.iter().flat_map(|t| &t.tracks) {
                let mut t = lock(t);
                if t.src == SOURCES[i].0 {
                    t.on = on;
                }
            }
        }
    }

    pub fn state(&self) -> Value {
        let s = lock(&self.state);
        let mut v = json!({"recording": s.take.is_some(), "sec": 0.0, "on": {"mic": s.on[0], "sys": s.on[1]}, "levels": {}, "missing": {}, "path": ""});
        if let Some(t) = &s.take {
            (v["sec"], v["path"]) = (json!(t.t0.elapsed().as_secs_f64()), json!(t.path));
            t.missing.iter().for_each(|(name, why)| v["missing"][*name] = json!(why));
            for (t, _) in &t.tracks {
                let t = lock(t);
                let name = SOURCES.iter().find(|x| x.0 == t.src).unwrap().1;
                v["levels"][name] = json!(if t.on { t.level } else { 0.0 });
                if !t.error.is_empty() {
                    v["missing"][name] = json!(t.error);
                }
            }
        }
        v
    }

    /// Закрыть источники, выровнять дорожки по длине записи и свести в один файл. -> (файл, секунд записи).
    pub fn stop(&self) -> Result<(PathBuf, f64)> {
        let mut s = lock(&self.state);
        let Take { path, t0, tracks, .. } = s.take.take().context("Запись не идёт")?;
        drop(s);
        let frames = (t0.elapsed().as_secs_f64() * SR as f64) as usize;
        let (tracks, inputs): (Vec<_>, Vec<_>) = tracks.into_iter().unzip();
        inputs.into_iter().for_each(Input::close);
        let (mut parts, mut peaks) = (vec![], vec![]);
        for t in &tracks {
            let mut t = lock(t);
            let rest = frames.saturating_sub(t.written);
            t.silence(rest).and_then(|_| Ok(t.file.flush()?)).ok(); // места нет – сводится то, что записалось
            parts.push(t.path.clone());
            peaks.push(t.peak);
        }
        // отдельные дорожки – только если звучали обе: иначе всех в переговорке подписало бы пользователем
        let both = parts.len() == 2 && peaks.iter().all(|&p| p > HEARD);
        self.tools.mix(&parts, &path, both).map_err(|e| {
            let names: Vec<String> = parts.iter().map(|p| crate::results::name(p)).collect();
            anyhow!("{e:#}. Записанное – в {} в {}", names.join(", "), path.parent().unwrap().display())
        })?;
        drop(tracks); // файлы закрыты: можно удалить
        parts.iter().for_each(|p| { std::fs::remove_file(p).ok(); });
        Ok((path, frames as f64 / SR as f64))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_track_keeps_its_place_and_silence() {
        let d = crate::testing::folder("recorder");
        std::fs::create_dir_all(&d).unwrap();
        let p = d.join("з.sys.part.wav");
        let got = Arc::new(Mutex::new(vec![]));
        let g = got.clone();
        let tap: Tap = Arc::new(move |_, a, at| g.lock().unwrap().push((at, a.len())));
        let mut t = Track::new(Src::Sys, p.clone(), Instant::now() - Duration::from_secs(2), true, Some(tap)).unwrap();
        t.put(&[0.5; 4800]).unwrap(); // первый кусок – на второй секунде записи
        let first = t.written;
        assert!((95_000..100_000).contains(&first), "{first}");
        t.on = false;
        t.put(&[0.9; 4800]).unwrap(); // приглушён: тишина, место занято
        assert_eq!((t.written, t.peak, t.level), (first + 4800, 0.5, 0.0));
        t.file.flush().unwrap();
        let wav: Vec<i16> = hound::WavReader::open(&p).unwrap().into_samples().map(|s| s.unwrap()).collect();
        assert_eq!((wav.len(), wav[0], wav[first - 1], wav[first]), (first + 4800, 0, 16384, 0));
        let got = got.lock().unwrap();
        assert_eq!(got[got.len() - 2..], [(first - 4800, 4800), (first, 4800)]);
        assert!(got.iter().all(|g| g.1 <= SR)); // тишина – кусками, сколько бы её ни было
        assert!(got.windows(2).all(|g| g[0].0 + g[0].1 == g[1].0)); // и без пропусков
    }

    /// Раньше: ноутбук уснул посреди встречи – сотни кусков тишины разом, и текст на ходу выключался: «не успевает».
    #[test]
    fn long_silence_is_only_marked_for_live_text() {
        let p = crate::testing::folder("d-long").join("з.sys.wav");
        let got: Arc<Mutex<Vec<(usize, usize)>>> = Default::default();
        let g = got.clone();
        let mut t = Track::new(Src::Sys, p, Instant::now() - Duration::from_secs(1), true, Some(Arc::new(move |_, x, at| lock(&g).push((at, x.len()))))).unwrap();
        t.put(&[0.5; 4800]).unwrap();
        lock(&got).clear();
        let slept = t.written;
        t.t0 -= Duration::from_secs(60);
        t.put(&[0.5; 4800]).unwrap();
        let woke = t.written - 4800;
        assert!((59 * SR..61 * SR).contains(&(woke - slept)), "{}", woke - slept);
        assert_eq!(lock(&got)[..], [(slept, 0), (woke, 0), (woke, 4800)]);
    }
}
