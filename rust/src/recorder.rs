//! Диктофон: микрофон и звук компьютера, каждый – своей дорожкой рядом с будущим файлом; по «Стоп» ffmpeg
//! сводит их в .m4a. Источники открыты всю запись, кнопка только приглушает свой, поэтому файл не рвётся. Программа упала
//! посреди записи – дорожки (.part.wav) остаются.
use std::cell::Cell;
use std::collections::HashMap;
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

pub const SOURCES: [(Src, &str); 2] = [(Src::Mic, "mic"), (Src::Sys, "sys")];
const HEARD: f32 = 0.01; // пик (−40 дБ): источник действительно звучал, а не только был включён
const LAG: usize = SR; // звук компьютера, отставший от часов записи больше этого, дополняется тишиной
const LONG: usize = 5 * SR; // такую тишину текст на ходу не слушает, а узнаёт, до какого места она была
const BLOCK: usize = SR / 10;
const SETTLED: Duration = Duration::from_secs(1); // проработало столько – отключили, а не сломано с самого начала
const TRIES: usize = 5;
const WATCH: Duration = Duration::from_secs(1); // как часто смотреть, не пора ли писать с другого устройства

#[derive(Debug, Clone, PartialEq)]
pub struct Device {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Default)]
pub struct Devices {
    pub list: Vec<Device>,
    pub usual: String, // id того, что по умолчанию в Windows
}

/// Выбранное человеком устройство; None – как в Windows.
type Chosen = Option<Device>;

/// Что выбрано в настройках.
pub fn picked(source: &str) -> Option<Device> {
    places::device(source).map(|(id, name)| Device { id, name })
}

/// С чего писать сейчас: выбранное, а если его нет – то, что по умолчанию; пусто – не с чего. В другом разъёме id у
/// наушников новый, а имя прежнее.
fn target(now: &Devices, chosen: &Chosen) -> String {
    let mine = chosen.as_ref().and_then(|c| now.list.iter().find(|d| d.id == c.id).or_else(|| now.list.iter().find(|d| d.name == c.name)));
    mine.map_or(&now.usual, |d| &d.id).clone()
}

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
    instead: String, // выбранное устройство, вместо которого пишет то, что по умолчанию
    opens: usize,    // сколько раз открывалось устройство
    turn: usize,     // которое из них пишет: прежнее ещё закрывается, а его звук уже не нужен
    jump: bool,      // только что открылось: место до первого куска – тишина
    over: bool,      // запись закончилась
}

impl Track {
    fn new(src: Src, path: PathBuf, t0: Instant, on: bool, tap: Option<Tap>) -> Result<Self> {
        let spec = hound::WavSpec { channels: 1, sample_rate: SR as u32, bits_per_sample: 16, sample_format: hound::SampleFormat::Int };
        let file = hound::WavWriter::create(&path, spec)?;
        Ok(Self { src, path, file, t0, tap, on, peak: 0.0, level: 0.0, written: 0, saved: 0, error: String::new(), instead: String::new(),
                  opens: 0, turn: 0, jump: true, over: false })
    }

    /// Кусок звука. Первый с устройства – туда, где он прозвучал: они открываются не сразу и по-разному. Дальше тишиной дополняется
    /// только звук компьютера: у микрофона часы чуть расходятся с системными, и вставки резали бы речь.
    fn put(&mut self, chunk: &[f32]) -> Result<()> {
        let behind = ((self.t0.elapsed().as_secs_f64() * SR as f64) as usize).saturating_sub(chunk.len() + self.written);
        if behind > 0 && (self.jump || self.src == Src::Sys && behind > LAG) {
            self.silence(behind)?;
        }
        self.jump = false;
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

/// Чем заканчивается «Микрофон отключился: …».
const WAITING: &str = "запись с него продолжится, когда его подключат";

type Shared = Arc<Mutex<Track>>;

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Поток, который читает устройство в дорожку. Устройство отключили посреди записи – дальше пишет то, что по умолчанию,
/// а не с чего – ждёт, пока что-нибудь подключат. Выбранное вернулось или в Windows сменили устройство – переходит на него.
struct Input {
    stop: Arc<AtomicBool>,
    leave: Arc<AtomicBool>, // закрыть то устройство, что открыто сейчас
    thread: JoinHandle<()>,
}

/// Что открыто сейчас и на что перейти, когда попросят закрыть.
#[derive(Default)]
struct Seat {
    open: String,
    go: String,
}

#[derive(Debug)]
struct Hung;
impl std::fmt::Display for Hung {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("устройство не отвечает")
    }
}
impl std::error::Error for Hung {}

impl Input {
    /// strict – только выбранное: не открылось – ошибка, а не то, что по умолчанию.
    fn open(tools: Arc<dyn Tools>, track: Shared, chosen: Chosen, strict: bool) -> Result<Self> {
        let src = lock(&track).src;
        let now = tools.devices(src).unwrap_or_default();
        let first = target(&now, &chosen);
        match Self::start(tools.clone(), track.clone(), chosen.clone(), strict, first.clone()) {
            // выбранное зависло – пока с того, что по умолчанию
            Err(e) if e.is::<Hung>() && !strict && !now.usual.is_empty() && now.usual != first => Self::start(tools, track, chosen, strict, now.usual),
            r => r,
        }
    }

    fn start(tools: Arc<dyn Tools>, track: Shared, chosen: Chosen, strict: bool, first: String) -> Result<Self> {
        let (stop, leave) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
        let (tx, rx) = channel();
        let src = lock(&track).src;
        let seat = Arc::new(Mutex::new(Seat::default()));
        let (s, l) = (stop.clone(), leave.clone());
        let (tools2, chosen2, seat2, s2, l2) = (tools.clone(), chosen.clone(), seat.clone(), stop.clone(), leave.clone());
        let thread = places::spawn(move || {
            let look = || tools.devices(src).unwrap_or_default();
            let (mine, since, mut tries) = (Cell::new(0), Cell::new(Instant::now()), 0); // mine: 0 – ещё не открывалось
            let mut id = first;
            loop {
                l.store(false, Ordering::Relaxed);
                if s.load(Ordering::Relaxed) {
                    return;
                }
                lock(&seat).open = id.clone();
                let before = mine.get();
                let other = chosen.as_ref().is_some_and(|c| c.id != id && !tools.devices(src).is_ok_and(|d| d.list.iter().any(|x| x.id == id && x.name == c.name)));
                let mut opened = || {
                    let mut t = lock(&track);
                    if t.over || s.load(Ordering::Relaxed) || mine.get() != 0 && t.turn != mine.get() { // уже не ждут или сменили
                        return;
                    }
                    t.opens += 1;
                    (t.turn, t.jump) = (t.opens, true);
                    t.error.clear();
                    t.instead = chosen.as_ref().filter(|_| other).map_or(String::new(), |c| c.name.clone());
                    mine.set(t.turn);
                    since.set(Instant::now());
                    tx.send(Ok(())).ok();
                };
                let r = tools.capture(src, &id, &l, &mut opened, &mut |chunk| {
                    let mut t = lock(&track);
                    if t.turn == mine.get() && !t.over { t.put(chunk) } else { Ok(()) }
                });
                let Err(e) = r else { // «Стоп» или пора на другое устройство
                    (id, tries) = (lock(&seat).go.clone(), 0);
                    continue;
                };
                if mine.get() == 0 {
                    let spare = look().usual;
                    if !strict && !spare.is_empty() && spare != id { // подключено, но занято другой программой
                        id = spare;
                        continue;
                    }
                    s.store(true, Ordering::Relaxed);
                    tx.send(Err(e)).ok();
                    return;
                }
                let opened = mine.get() != before;
                // дождались, а оно сразу пропало (наушники по Bluetooth переподключаются) – ждать заново
                tries = if opened && (tries > TRIES || since.get().elapsed() > SETTLED) { 1 } else { tries + 1 };
                let mut t = lock(&track);
                if t.over || t.turn != mine.get() || s.load(Ordering::Relaxed) {
                    return;
                }
                t.level = 0.0;
                if tries == 1 {
                    crate::journal::write(&format!("ОШИБКА, {} отключился посреди записи: {e:#}", source(src)));
                }
                if tries > TRIES {
                    if opened { // открывается и сразу ломается: ждать нечего
                        t.error = format!("{e:#}");
                        s.store(true, Ordering::Relaxed);
                        return;
                    }
                    t.error = WAITING.into();
                }
                drop(t);
                std::thread::sleep(Duration::from_millis(300)); // Windows не сразу назначает другое по умолчанию
                let now = look();
                id = target(&now, &chosen);
                if tries % 3 == 0 { // выбранное есть, но не открывается
                    id = now.usual;
                }
            }
        });
        places::spawn(move || { // своим потоком: опрос Windows не задержит звук
            let (mut failed, mut stuck) = (HashMap::<String, usize>::new(), Vec::<(String, JoinHandle<()>)>::new());
            while !s2.load(Ordering::Relaxed) {
                std::thread::sleep(WATCH);
                let now = tools2.devices(src).unwrap_or_default();
                let open = lock(&seat2).open.clone();
                failed.retain(|id, _| *id != open && now.list.iter().any(|d| d.id == *id)); // подключили заново – и пробовать заново
                stuck.retain(|(_, t)| !t.is_finished());
                for next in [target(&now, &chosen2), now.usual.clone()] { // выбранное, а не открывается – что сейчас в Windows
                    if next.is_empty() || next == open {
                        break;
                    }
                    let n = failed.entry(next.clone()).or_default();
                    *n += 1;
                    if *n > TRIES && *n % 10 != 0 || stuck.iter().any(|(id, _)| *id == next) { // занято надолго – спрашивать реже
                        continue;
                    }
                    // микрофон наушников по Bluetooth включается секунды две: пока он не готов, пишет прежний
                    let go = || { lock(&seat2).go = next.clone(); l2.store(true, Ordering::Relaxed) };
                    let (opened, thread) = warm(&tools2, src, &next, &s2, go, || lock(&seat2).open != open);
                    stuck.push((next, thread));
                    if opened {
                        break;
                    }
                }
            }
        });
        let opened = rx.recv_timeout(Duration::from_secs(5)).unwrap_or_else(|_| Err(Hung.into()));
        if opened.is_err() { // откроется позже – писать ему уже некуда
            stop.store(true, Ordering::Relaxed);
            leave.store(true, Ordering::Relaxed);
        }
        opened.map(|_| Self { stop, leave, thread })
    }

    fn close(self) {
        self.stop.store(true, Ordering::Relaxed);
        self.leave.store(true, Ordering::Relaxed);
        let t = Instant::now();
        while !self.thread.is_finished() && t.elapsed() < Duration::from_secs(3) { // зависшее устройство запись не держит
            std::thread::sleep(Duration::from_millis(5));
        }
    }
}

/// Включить устройство заранее: открылось – ready, и держать его, пока не заработает основной поток (taken). -> открылось ли.
fn warm(tools: &Arc<dyn Tools>, src: Src, id: &str, stop: &AtomicBool, ready: impl Fn(), taken: impl Fn() -> bool) -> (bool, JoinHandle<()>) {
    let (end, open) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicBool::new(false)));
    let (t, id, e, o) = (tools.clone(), id.to_string(), end.clone(), open.clone());
    let thread = places::spawn(move || t.capture(src, &id, &e, &mut || o.store(true, Ordering::Relaxed), &mut |_| Ok(())).unwrap_or(()));
    let wait = |sec, done: &dyn Fn() -> bool| {
        let t = Instant::now();
        while !done() && !thread.is_finished() && !stop.load(Ordering::Relaxed) && t.elapsed() < Duration::from_secs(sec) {
            std::thread::sleep(Duration::from_millis(20));
        }
    };
    wait(5, &|| open.load(Ordering::Relaxed));
    let opened = open.load(Ordering::Relaxed);
    if opened {
        ready();
        wait(3, &taken);
        wait(1, &|| false); // основной поток взялся за устройство, но ещё открывает
    }
    end.store(true, Ordering::Relaxed);
    (opened, thread)
}

/// Микрофон или то, что играет в динамиках (loopback); id пустой – по умолчанию. Windows сама приводит звук к 48 кГц моно.
#[cfg(windows)]
pub fn capture(src: Src, id: &str, stop: &AtomicBool, opened: &mut dyn FnMut(), put: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
    use wasapi::*;
    use windows_sys::Win32::System::Threading::{GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_HIGHEST};
    // распознавание занимает быстрые ядра целиком: звук не должен ждать его и теряться
    unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST) };
    crate::cpu::full_speed();
    initialize_mta().ok()?;
    let mut client = device(src, id)?.get_iaudioclient()?;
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
fn way(src: Src) -> wasapi::Direction {
    match src { Src::Mic => wasapi::Direction::Capture, Src::Sys => wasapi::Direction::Render }
}

#[cfg(windows)]
fn device(src: Src, id: &str) -> Result<wasapi::Device> {
    let all = wasapi::DeviceEnumerator::new()?;
    if !id.is_empty() {
        return Ok(all.get_device(id)?);
    }
    all.get_default_device(way(src)).with_context(|| match src { Src::Mic => "микрофон не найден", Src::Sys => "динамики не найдены" })
}

#[cfg(not(windows))]
pub fn capture(_: Src, _: &str, _: &AtomicBool, _: &mut dyn FnMut(), _: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
    bail!("диктофон пишет только в Windows")
}

fn source(src: Src) -> &'static str {
    match src { Src::Mic => "микрофон", Src::Sys => "звук компьютера" }
}

/// Подключённые микрофоны или динамики; ошибка – записывать не с чего.
pub fn devices(src: Src) -> Result<Devices> {
    #[cfg(windows)]
    return std::thread::spawn(move || { // свой поток: COM окна – другого вида
        wasapi::initialize_mta().ok()?;
        let all = wasapi::DeviceEnumerator::new()?.get_device_collection(way(src))?;
        let get = |i| -> Result<Device> { let d = all.get_device_at_index(i)?; Ok(Device { id: d.get_id()?, name: d.get_friendlyname()? }) };
        let list: Vec<Device> = (0..all.get_nbr_devices()?).filter_map(|i| get(i).ok()).collect(); // отключили, пока читали имя
        Ok(Devices { usual: device(src, "")?.get_id()?, list })
    }).join().unwrap_or_else(|_| bail!("ошибка в программе"));
    #[cfg(not(windows))]
    bail!("диктофон пишет только в Windows ({})", source(src))
}

/// «Диктофон 2026-12-05 14-30\Диктофон 2026-12-05 14-30.m4a»; такая папка уже есть – « (2)».
fn new_name(folder: &Path) -> PathBuf {
    let base = format!("{} {}", crate::places::word("Диктофон", "Recording"), chrono::Local::now().format("%Y-%m-%d %H-%M"));
    let stem = (1..).map(|n| if n == 1 { base.clone() } else { format!("{base} ({n})") }).find(|s| !folder.join(s).exists()).unwrap();
    folder.join(&stem).join(format!("{stem}.m4a"))
}

fn part(path: &Path, source: &str) -> PathBuf {
    path.with_file_name(format!("{}.{source}.part.wav", crate::results::stem(path)))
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
    switching: Mutex<()>, // устройства меняют по одному
    tools: Arc<dyn Tools>,
}

impl Default for Recorder {
    fn default() -> Self {
        Self::new(Arc::new(Real))
    }
}

impl Recorder {
    pub fn new(tools: Arc<dyn Tools>) -> Self {
        Self { state: Mutex::new(State { on: [true; 2], take: None, tap: None }), switching: Default::default(), tools }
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
            let part = part(&path, name);
            let open = || -> Result<_> {
                let t = Arc::new(Mutex::new(Track::new(src, part.clone(), take.t0, s.on[i], s.tap.clone())?));
                Ok((t.clone(), Input::open(self.tools.clone(), t, picked(name), false)?))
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
            bail!("Не удалось открыть ни один источник: {}", take.missing.iter().map(|m| m.1.as_str()).collect::<Vec<_>>().join("; "));
        }
        s.take = Some(take);
        Ok(path)
    }

    /// Дальше писать с этого устройства. Прежнее замолкает, когда новое уже открылось; не открылось – пишет прежнее.
    /// strict – ошибка, если не открылось именно оно. -> источника в записи не было, а теперь есть.
    pub fn switch(&self, src: Src, chosen: Option<Device>, strict: bool) -> Result<bool> {
        let _one = lock(&self.switching);
        let i = SOURCES.iter().position(|s| s.0 == src).unwrap();
        let (track, t0, new) = {
            let s = lock(&self.state);
            let Some(take) = &s.take else { return Ok(false) };
            match take.tracks.iter().find(|t| lock(&t.0).src == src) {
                Some(t) => (t.0.clone(), take.t0, None),
                None => { // в начале записи источника не было
                    let p = part(&take.path, SOURCES[i].1);
                    (Arc::new(Mutex::new(Track::new(src, p.clone(), take.t0, s.on[i], None)?)), take.t0, Some(p))
                }
            }
        };
        let opened = Input::open(self.tools.clone(), track.clone(), chosen, strict);
        let mut s = lock(&self.state);
        let (on, tap) = (s.on[i], s.tap.clone());
        let old = match (opened, s.take.as_mut().filter(|t| t.t0 == t0)) {
            (Ok(input), Some(take)) => {
                take.missing.retain(|m| m.0 != SOURCES[i].1);
                match take.tracks.iter_mut().find(|t| Arc::ptr_eq(&t.0, &track)) {
                    Some(t) => std::mem::replace(&mut t.1, input),
                    None => {
                        let mut t = lock(&track);
                        (t.on, t.tap) = (on, tap);
                        drop(t);
                        take.tracks.insert(i.min(take.tracks.len()), (track, input)); // микрофон – всегда первый
                        return Ok(true);
                    }
                }
            }
            (opened, _) => { // не открылось, или запись уже закончилась
                drop(s);
                let r = opened.map(Input::close);
                drop(track);
                new.iter().for_each(|p| { std::fs::remove_file(p).ok(); });
                return r.map(|_| false);
            }
        };
        drop(s);
        old.close();
        Ok(false)
    }

    /// Пишутся оба источника, пусть один и отключился на время.
    pub fn both(&self) -> bool {
        lock(&self.state).take.as_ref().is_some_and(|t| t.tracks.len() == SOURCES.len())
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
        let mut v = json!({"recording": s.take.is_some(), "sec": 0.0, "on": {"mic": s.on[0], "sys": s.on[1]}, "levels": {}, "missing": {}, "instead": {}, "opens": 0, "path": ""});
        if let Some(t) = &s.take {
            (v["sec"], v["path"]) = (json!(t.t0.elapsed().as_secs_f64()), json!(t.path));
            t.missing.iter().for_each(|(name, why)| v["missing"][*name] = json!(why));
            let mut opens = 0;
            for (t, _) in &t.tracks {
                let t = lock(t);
                opens += t.opens;
                let name = SOURCES.iter().find(|x| x.0 == t.src).unwrap().1;
                v["levels"][name] = json!(if t.on { t.level } else { 0.0 });
                if !t.error.is_empty() {
                    v["missing"][name] = json!(t.error);
                }
                if !t.instead.is_empty() {
                    v["instead"][name] = json!(t.instead);
                }
            }
            v["opens"] = json!(opens);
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
            t.over = true;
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
