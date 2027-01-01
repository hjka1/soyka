//! Модели: что есть, скачать, удалить, устройства этой машины.
//! Модели текста: GigaAM v4, GigaAM Multilingual-v2 и Whisper; ещё модели разметки голосов.
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use transcribe_cpp as tc;

use crate::queue::{Emit, Worker};
use crate::tools::Tools;
use crate::{asr, cpu, net, places};

pub const ROLES: &str = "roles";
const RELEASES: &str = "https://github.com/k2-fsa/sherpa-onnx/releases/download/";
const SEG: &str = "sherpa-onnx-pyannote-segmentation-3-0";

struct File {
    path: &'static str, // от папки моделей
    url: &'static str,
    sha256: &'static str,
}

const VAD: File = File { path: "vad/silero_vad.onnx", url: "asr-models/silero_vad.onnx",
                         sha256: "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6" };
const GIGAAM_FILES: [File; 2] = [
    File { path: "gigaam-v4-cpp/gigaam-v4-e2e-rnnt-Q8_0.gguf",
           url: "https://huggingface.co/handy-computer/gigaam-v4-e2e-rnnt-gguf/resolve/442d9ac7b0e71f6db48ad8021600a51bf48509c8/gigaam-v4-e2e-rnnt-Q8_0.gguf",
           sha256: "debd6179b9948beba5c60c0944285e577f732610dd50dee1233884e4b46e3e29" },
    VAD,
];
const MULTILINGUAL_FILES: [File; 2] = [
    File { path: "gigaam-ml-v2-cpp/gigaam-multilingual-v2-e2e-rnnt-Q8_0.gguf",
           url: "https://huggingface.co/handy-computer/gigaam-multilingual-v2-e2e-rnnt-gguf/resolve/900498822f139362454a97a487a9e9778ca57b01/gigaam-multilingual-v2-e2e-rnnt-Q8_0.gguf",
           sha256: "7918692c4479aef98a73df426df7d0487919676880f5ce667d8c484413cfaf03" },
    VAD,
];
/// Whisper в сборке ggml, 8 бит (large-v3 – 5 бит, 8 для неё не выложены).
macro_rules! whisper {
    ($file:literal, $sha256:literal) => {
        [File { path: concat!("whisper-cpp/", $file),
                url: concat!("https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/", $file), sha256: $sha256 }, VAD]
    };
}
const SMALL_FILES: [File; 2] = whisper!("ggml-small-q8_0.bin", "49c8fb02b65e6049d5fa6c04f81f53b867b5ec9540406812c643f177317f779f");
const MEDIUM_FILES: [File; 2] = whisper!("ggml-medium-q8_0.bin", "42a1ffcbe4167d224232443396968db4d02d4e8e87e213d3ee2e03095dea6502");
const TURBO_FILES: [File; 2] = whisper!("ggml-large-v3-turbo-q8_0.bin", "317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1");
const LARGE_FILES: [File; 2] = whisper!("ggml-large-v3-q5_0.bin", "d75795ecff3f83b5faa89d1900604ad8c780abd5739fae406de19f23ecd98ad1");
const ROLE_FILES: [File; 2] = [
    File { path: "diar/sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx",
           url: "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
           sha256: "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488" }, // архива, не модели
    File { path: "diar/nemo_en_titanet_small.onnx", url: "speaker-recongition-models/nemo_en_titanet_small.onnx",
           sha256: "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e" },
];

/// Модель текста. Ключ – он же метка в именах результатов.
pub struct Model {
    pub key: &'static str,
    pub asr: &'static str,
    pub size: Option<&'static str>, // размер Whisper
    pub title: &'static str,
    mb: u64,
    files: &'static [File],
    languages: Option<&'static [&'static str]>, // None – около сотни, список у окна
}

pub const WHISPER: &str = "whisper";
const AUTO_ONLY: &[&str] = &["auto"]; // язык не задаётся: русский и английский модель различает сама
const MULTILINGUAL: &[&str] = &["auto", "ru", "en", "kk", "ky", "uz", "be", "fr", "es", "ba", "ka", "hy", "ro", "tk", "az", "tg", "de", "it", "nl", "pl", "pt", "tt"];
pub static MODELS: [Model; 6] = [
    Model { key: asr::TAG, asr: asr::TAG, size: None, title: "GigaAM v4", mb: 256, files: &GIGAAM_FILES, languages: Some(AUTO_ONLY) },
    Model { key: "gigaam-ml-v2", asr: "gigaam-ml-v2", size: None, title: "GigaAM Multilingual-v2", mb: 828, files: &MULTILINGUAL_FILES, languages: Some(MULTILINGUAL) },
    Model { key: "whisper-small", asr: WHISPER, size: Some("small"), title: "Whisper small", mb: 265, files: &SMALL_FILES, languages: None },
    Model { key: "whisper-medium", asr: WHISPER, size: Some("medium"), title: "Whisper medium", mb: 824, files: &MEDIUM_FILES, languages: None },
    Model { key: "whisper-large-v3-turbo", asr: WHISPER, size: Some("large-v3-turbo"), title: "Whisper large-v3-turbo", mb: 875, files: &TURBO_FILES, languages: None },
    Model { key: "whisper-large-v3", asr: WHISPER, size: Some("large-v3"), title: "Whisper large-v3", mb: 1082, files: &LARGE_FILES, languages: None },
];

pub fn get(key: &str) -> Option<&'static Model> {
    MODELS.iter().find(|m| m.key == key)
}

pub fn gigaam() -> &'static Model {
    get(asr::TAG).unwrap()
}

impl Model {
    /// Язык модели не задаётся.
    pub fn language_free(&self) -> bool {
        self.languages == Some(AUTO_ONLY)
    }

    pub fn speaks(&self, lang: &str) -> bool {
        self.languages.is_none_or(|l| l.contains(&lang))
    }

    /// Файл самой модели.
    pub fn file(&self, models: &Path) -> PathBuf {
        models.join(self.files[0].path)
    }
}

/// Скорость модели относительно GigaAM v4 RNN-T: для оценки времени по чужим прогонам.
pub fn speed(key: &str) -> Option<f64> {
    Some(match key {
        "gigaam-v4-rnnt" => 1.0,
        "gigaam-v4-rnnt-cpp" => 0.88,
        "gigaam-v4-ctc" => 1.12,
        "gigaam-ml-v2" => 2.3,
        "whisper-small" => 3.5,
        "whisper-medium" => 9.3,
        "whisper-large-v3-turbo" => 12.0,
        "whisper-large-v3" => 18.0,
        _ => return None,
    })
}

/// Где лежат файлы модели.
#[cfg(test)]
pub fn paths(key: &str, models: &Path) -> Vec<PathBuf> {
    files(key).iter().map(|f| models.join(f.path)).collect()
}

fn files(key: &str) -> &'static [File] {
    if key == ROLES { &ROLE_FILES } else { get(key).map_or(&[], |m| m.files) }
}

fn full_mb(key: &str) -> u64 {
    if key == ROLES { 47 } else { get(key).map_or(0, |m| m.mb) }
}

pub fn downloaded(key: &str, models: &Path) -> bool {
    !files(key).is_empty() && files(key).iter().all(|f| models.join(f.path).exists())
}

/// Чего не хватает, чтобы начать: строка в «Моделях», где в окне сказать, что скачать.
pub fn missing(key: &str, speakers: bool, models: &Path) -> Vec<Value> {
    let mut out = vec![];
    if let Some(m) = get(key).filter(|_| !downloaded(key, models)) {
        out.push(json!({"key": key, "field": "model", "what": "модель", "title": format!("модель {}", m.title), "mb": m.mb}));
    }
    if speakers && !downloaded(ROLES, models) {
        out.push(json!({"key": ROLES, "field": "speakers", "what": "модели определения спикеров", "title": "модели определения спикеров", "mb": full_mb(ROLES)}));
    }
    out
}

// ---------------------------------------------------------------- скачивание

/// Файл с докачкой с места обрыва; check – тот ли он, до этого на место не встаёт. tick(байт этого файла) вернула false –
/// отменили (Ok(false)).
pub fn download(url: &str, dst: &Path, check: &dyn Fn(&Path) -> Result<bool>, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
    let part = places::with_suffix(dst, ".part");
    std::fs::create_dir_all(dst.parent().unwrap())?;
    let agent = net::agent(url)?;
    let mut failed = 0;
    let go_on = |tick: &mut dyn FnMut(u64) -> bool| tick(part.metadata().map_or(0, |m| m.len()));
    loop {
        match piece(&agent, url, &part, tick) {
            Ok(true) => break,
            Ok(false) => return Ok(false),
            Err(e) => {
                failed += 1;
                if failed >= 8 || matches!(e.downcast_ref(), Some(ureq::Error::Status(401 | 403 | 404, _))) {
                    return Err(anyhow!("{}. Запустите ещё раз, скачанное не пропадёт", net::why(&e)));
                }
                for _ in 0..(2 * failed).min(10) * 5 { // отмену слышно и без связи
                    if !go_on(tick) {
                        return Ok(false);
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
            }
        }
    }
    if !check(&part)? { // не прочитался – скачанное остаётся: в следующий раз только проверить
        std::fs::remove_file(&part)?;
        bail!("{}: файл не совпал с проверенным. Запустите ещё раз", crate::results::name(dst));
    }
    std::fs::rename(&part, dst)?;
    Ok(true)
}

/// Проверка по sha256.
fn is(sha256: &str) -> impl Fn(&Path) -> Result<bool> + '_ {
    move |p| {
        let mut hash = Sha256::new();
        std::io::copy(&mut std::fs::File::open(p)?, &mut hash)?;
        let got: String = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
        Ok(got == sha256)
    }
}

fn piece(agent: &ureq::Agent, url: &str, part: &Path, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
    let mut have = part.metadata().map_or(0, |m| m.len());
    let mut request = agent.get(url);
    if have > 0 {
        request = request.set("Range", &format!("bytes={have}-"));
    }
    let r = match request.call() {
        Err(ureq::Error::Status(416, r)) => {
            let size = r.header("Content-Range").and_then(|v| v.rsplit('/').next()?.parse::<u64>().ok());
            if size.is_none_or(|s| s == have) { // скачан весь; целый ли – скажет проверка
                return Ok(true);
            }
            have = 0; // не тот файл: заново
            agent.get(url).call()?
        }
        r => r?,
    };
    if have > 0 && r.status() != 206 {
        have = 0; // сервер не умеет докачку: заново
    }
    let total = have + r.header("Content-Length").and_then(|v| v.parse::<u64>().ok()).unwrap_or(0);
    let mut f = std::fs::OpenOptions::new().create(true).write(true).append(have > 0).truncate(have == 0).open(part)?;
    let (mut body, mut buf) = (r.into_reader(), vec![0; 1 << 18]);
    loop {
        let n = body.read(&mut buf)?;
        if n == 0 {
            break;
        }
        f.write_all(&buf[..n])?;
        have += n as u64;
        if !tick(have) {
            return Ok(false);
        }
    }
    if have < total {
        bail!("связь прервалась");
    }
    Ok(true)
}

/// Модель сегментации – из архива; на место – последним шагом: оборванная распаковка не оставит половину.
fn unpack(archive: &Path, dst: &Path) -> Result<()> {
    let mut tar = tar::Archive::new(bzip2::read::BzDecoder::new(std::fs::File::open(archive)?));
    for e in tar.entries()? {
        let mut e = e?;
        if e.path()? == Path::new(SEG).join("model.int8.onnx") {
            std::fs::create_dir_all(dst.parent().unwrap())?;
            let tmp = places::with_suffix(dst, ".tmp");
            e.unpack(&tmp)?;
            std::fs::rename(&tmp, dst)?;
            return Ok(std::fs::remove_file(archive)?);
        }
    }
    bail!("в архиве нет модели")
}

/// Скачать недостающие файлы модели. false – отменили.
pub fn fetch(key: &str, models: &Path, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
    let mut before = 0;
    for f in files(key) {
        let dst = models.join(f.path);
        if !dst.exists() {
            let archive = f.url.ends_with(".tar.bz2");
            let to = if archive { models.join("diar").join(format!("{SEG}.tar.bz2")) } else { dst.clone() };
            let url = if f.url.starts_with("https:") { f.url.into() } else { format!("{RELEASES}{}", f.url) };
            let mut last = 0;
            if !download(&url, &to, &is(f.sha256), &mut |n| { last = n; tick(before + n) })? {
                return Ok(false);
            }
            before += last;
            if archive {
                unpack(&to, &dst)?;
            }
        }
    }
    Ok(true)
}

// ---------------------------------------------------------------- для окна

/// Как назвать видеокарту в окне: «Intel(R) Iris(R) Xe Graphics» – «Видеокарта Intel Iris Xe». Имя незнакомого
/// производителя – как есть.
fn card_title(name: &str) -> String {
    let known = ["nvidia", "intel", "amd", "radeon"].iter().any(|v| name.to_lowercase().contains(v));
    if !known {
        return format!("Видеокарта {}", name.trim()).trim().into();
    }
    let clean = ["(R)", "(TM)", "(r)", "(tm)", "®", "™", "with Max-Q Design"].iter().fold(name.to_string(), |s, mark| s.replace(mark, " "));
    let extra = |w: &str| ["Graphics", "GeForce", "Laptop", "GPU"].contains(&w) || w.starts_with('(') && w.ends_with("GB)"); // «(16GB)» – память
    let words: Vec<&str> = clean.split_whitespace().filter(|w| !extra(w)).collect();
    format!("Видеокарта {}", words.join(" "))
}

/// Модели, их языки и устройства этой машины. full – полное имя видеокарты, для подсказки.
pub fn info() -> Value {
    tc::disable_logging();
    let card = tc::init_backends_default().ok().and_then(|_| asr::vulkan_card(tc::devices()));
    let mut devices = vec![json!({"key": "cpu", "title": "Процессор", "ok": true, "note": "", "setup": ""})];
    if let Some(card) = card {
        devices.push(json!({"key": "vulkan", "title": card_title(&card.description), "ok": true, "note": "", "full": card.description, "setup": ""}));
    }
    let cards: Vec<&str> = devices.iter().filter_map(|d| d["full"].as_str()).collect();
    crate::journal::write(&format!("Потоков {} из {}, видеокарта: {}", cpu::threads(), std::thread::available_parallelism().map_or(0, |n| n.get()), if cards.is_empty() { "нет".into() } else { cards.join(", ") }));
    let row = |m: &Model| json!({"key": m.key, "asr": m.asr, "model": m.size, "title": m.title, "devices": devices,
                                 "languages": m.languages});
    json!({"models": MODELS.iter().map(row).collect::<Vec<_>>(),
           "cpu_threads": cpu::threads(), "cpu_hybrid": cpu::hybrid(), "cpu_total": std::thread::available_parallelism().map_or(0, |n| n.get())})
}

#[derive(Default)]
struct State {
    jobs: Vec<String>, // первая качается, остальные ждут
    pct: u64,
    auto: bool, // очередь запустится сама, когда всё скачается
    working: bool,
}

/// Скачивание по одной в фоне, «Начать» с проверкой, что всё скачано.
pub struct Store {
    worker: Arc<Worker>,
    emit: Emit,
    tools: Arc<dyn Tools>,
    state: Mutex<State>,
    /// «Начать», «Скачать», «Удалить» и смена папки – по одному: иначе очередь запустилась бы с моделью, которую удаляют.
    turn: Mutex<()>,
}

impl Store {
    pub fn new(worker: Arc<Worker>, emit: Emit, tools: Arc<dyn Tools>) -> Arc<Self> {
        Arc::new(Self { worker, emit, tools, state: Default::default(), turn: Default::default() })
    }

    fn turn(&self) -> MutexGuard<'_, ()> {
        self.turn.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn downloads(&self) -> Value {
        let s = self.state.lock().unwrap();
        json!({"jobs": s.jobs, "pct": s.pct, "auto": s.auto})
    }

    pub fn auto(&self) -> bool {
        self.state.lock().unwrap().auto
    }

    pub fn working(&self) -> bool {
        self.state.lock().unwrap().working
    }

    fn changed(&self) {
        let mut e = self.downloads();
        e["type"] = json!("download");
        (self.emit)(e);
    }

    pub fn missing(&self) -> Vec<Value> {
        places::models().map_or(vec![], |d| missing(&self.worker.queue.opts().tag(), self.worker.needs_speakers(), &d))
    }

    pub fn rows(&self) -> Value {
        let d = match places::models() {
            Ok(d) => d,
            Err(e) => return json!({"error": e.to_string(), "rows": []}),
        };
        let row = |key: &str, title: &str, group: &str| {
            let disk: u64 = files(key).iter().filter(|f| f.path != VAD.path).filter_map(|f| Some([d.join(f.path), places::with_suffix(&d.join(f.path), ".part")].iter().find_map(|p| p.metadata().ok())?.len())).sum::<u64>() / 1_000_000;
            let have = downloaded(key, &d);
            json!({"key": key, "title": title, "group": group, "downloaded": have, "present": have || disk > 0,
                   "mb": if have || disk > 0 { disk } else { full_mb(key) }, "full": full_mb(key), "problem": ""})
        };
        let mut out = self.downloads();
        let texts = MODELS.iter().map(|m| row(m.key, m.title, "asr"));
        out["rows"] = texts.chain([row(ROLES, "Определение спикеров", "roles")]).collect();
        out["downloading"] = json!(out["jobs"][0].as_str().unwrap_or(""));
        out
    }

    /// Запустить очередь, если всё скачано; иначе – что мешает.
    pub fn start(self: &Arc<Self>) -> String {
        let _one = self.turn();
        self.start_now()
    }

    fn start_now(&self) -> String {
        if self.working() {
            return "Дождитесь, пока скачается модель".into();
        }
        let need: Vec<String> = self.missing().iter().map(|x| x["title"].as_str().unwrap().to_string()).collect();
        if !need.is_empty() {
            return format!("Скачайте {}: Настройки → Модели", need.join(", "));
        }
        if self.worker.start() { String::new() } else { "Очередь уже идёт".into() }
    }

    /// «Скачать и начать»: чего не хватает – скачивается, потом очередь запускается сама.
    pub fn start_or_fetch(self: &Arc<Self>) -> String {
        let _one = self.turn();
        let need = self.missing();
        if need.is_empty() && !self.working() {
            return self.start_now();
        }
        self.state.lock().unwrap().auto = true;
        for x in need {
            let msg = self.download_now(x["key"].as_str().unwrap());
            if !msg.is_empty() {
                self.state.lock().unwrap().auto = false;
                return msg;
            }
        }
        self.changed();
        String::new()
    }

    pub fn download(self: &Arc<Self>, key: &str) -> String {
        let _one = self.turn();
        self.download_now(key)
    }

    fn download_now(self: &Arc<Self>, key: &str) -> String {
        if files(key).is_empty() {
            return "Нет такой модели".into();
        }
        let d = match places::models() {
            Ok(d) => d,
            Err(e) => return e.to_string(),
        };
        if self.worker.busy() {
            return "Чтобы скачать модель, остановите очередь".into();
        }
        {
            let mut s = self.state.lock().unwrap();
            if !s.jobs.iter().any(|j| j == key) {
                s.jobs.push(key.into());
            }
            if !std::mem::replace(&mut s.working, true) {
                let me = self.clone();
                places::spawn(move || me.work(d));
            }
        }
        self.changed();
        String::new()
    }

    pub fn cancel(&self, key: &str) {
        let need = self.missing().iter().any(|x| x["key"] == key);
        {
            let mut s = self.state.lock().unwrap();
            s.jobs.retain(|j| j != key);
            s.auto &= !need;
        }
        self.changed();
    }

    /// «Стоп», пока очередь ждёт скачивания.
    pub fn cancel_auto(&self) {
        for x in self.missing() {
            self.cancel(x["key"].as_str().unwrap());
        }
        self.state.lock().unwrap().auto = false;
        self.changed();
    }

    fn work(self: Arc<Self>, d: PathBuf) {
        loop {
            let key = {
                let mut s = self.state.lock().unwrap();
                s.pct = 0;
                match s.jobs.first() {
                    Some(k) => k.clone(),
                    None => {
                        s.working = false;
                        break;
                    }
                }
            };
            self.changed();
            let had: u64 = files(&key).iter().filter_map(|f| d.join(f.path).metadata().ok()).map(|m| m.len()).sum();
            let got = self.tools.fetch(&key, &d, &mut |n| {
                let pct = ((had + n) * 100 / (full_mb(&key) * 1_000_000)).min(99);
                let mut s = self.state.lock().unwrap();
                if s.jobs.first() != Some(&key) {
                    return false;
                }
                if std::mem::replace(&mut s.pct, pct) != pct {
                    drop(s);
                    self.changed();
                }
                true
            });
            let mut text = String::new();
            {
                let mut s = self.state.lock().unwrap();
                match &got {
                    Ok(true) => s.jobs.retain(|j| *j != key),
                    Ok(false) => {} // отменили; поставили снова – качается заново
                    Err(_) if !s.jobs.contains(&key) => {} // отменили, пока ждали связи
                    Err(e) => {
                        s.jobs.retain(|j| *j != key);
                        s.auto = false;
                        text = format!("Не удалось скачать: {e:#}");
                    }
                }
            }
            (self.emit)(json!({"type": "models", "text": text, "key": if matches!(got, Ok(true)) { &key } else { "" }}));
        }
        if std::mem::take(&mut self.state.lock().unwrap().auto) {
            let msg = self.start();
            if !msg.is_empty() {
                (self.emit)(json!({"type": "queue", "message": msg}));
            }
        }
        self.changed();
    }

    pub fn delete(&self, key: &str) -> Value {
        let _one = self.turn();
        if self.working() {
            return json!({"error": "Идёт скачивание модели"});
        }
        if !self.worker.reset() { // загруженная модель держит свои файлы
            return json!({"error": "Чтобы удалить модель, остановите очередь"});
        }
        let gone = || -> Result<()> {
            let d = places::models()?;
            for p in files(key).iter().filter(|f| f.path != VAD.path).map(|f| d.join(f.path)) {
                for p in [places::with_suffix(&p, ".part"), p].iter().filter(|p| p.exists()) {
                    std::fs::remove_file(p).with_context(|| p.display().to_string())?;
                }
            }
            Ok(())
        };
        match gone() {
            Ok(()) => {
                let mut r = self.rows();
                r["message"] = json!("");
                r
            }
            Err(e) => json!({"error": format!("Не удалось удалить: {e:#}")}),
        }
    }

    /// Новая папка моделей – если очередь стоит и ничего не скачивается.
    pub fn set_folder(&self, path: &str) -> bool {
        let _one = self.turn();
        !self.working() && self.worker.reset() && places::save_settings(json!({"models_dir": path})).is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};

    #[test]
    fn a_card_is_called_by_its_short_name() {
        for (name, short) in [
            ("Intel(R) Iris(R) Xe Graphics", "Intel Iris Xe"),
            ("Intel(R) UHD Graphics 770", "Intel UHD 770"),
            ("Intel(R) Arc(TM) A770 Graphics", "Intel Arc A770"),
            ("Intel(R) Arc(TM) 140V GPU (16GB)", "Intel Arc 140V"),
            ("NVIDIA GeForce RTX 4070 Laptop GPU", "NVIDIA RTX 4070"),
            ("NVIDIA GeForce RTX 4060 Ti", "NVIDIA RTX 4060 Ti"),
            ("NVIDIA GeForce GTX 1650 with Max-Q Design", "NVIDIA GTX 1650"),
            ("AMD Radeon RX 7800 XT", "AMD Radeon RX 7800 XT"),
            ("AMD Radeon(TM) Graphics", "AMD Radeon"),
            ("AMD Radeon(TM) 780M", "AMD Radeon 780M"),
            ("Qualcomm(R) Adreno(TM) X1-85 GPU", "Qualcomm(R) Adreno(TM) X1-85 GPU"), // незнакомое – как есть
        ] {
            assert_eq!(card_title(name), format!("Видеокарта {short}"));
        }
        assert_eq!(card_title(""), "Видеокарта");
    }

    #[test]
    fn a_missing_model_is_the_chosen_one() {
        let d = crate::testing::folder("missing");
        let keys = |key: &str, speakers: bool| missing(key, speakers, &d).iter().map(|x| x["key"].as_str().unwrap().to_string()).collect::<Vec<_>>();
        assert_eq!(keys("whisper-medium", true), ["whisper-medium", ROLES]);
        for f in files("whisper-medium") {
            crate::results::write(&d.join(f.path), "м").unwrap();
        }
        assert!(keys("whisper-medium", false).is_empty() && !downloaded("whisper-small", &d) && !downloaded("нет такой", &d));
        assert_eq!(keys(asr::TAG, false), [asr::TAG]); // детектор речи общий, а модель – своя
        for m in &MODELS {
            assert!(crate::results::is_tag(m.key) && speed(m.key).is_some() && m.files[0].sha256.len() == 64, "{}", m.key);
        }
    }

    #[test]
    fn only_the_model_is_taken_from_the_archive() {
        let d = crate::testing::folder("unpack");
        let (archive, dst) = (d.join("а.tar.bz2"), d.join("diar").join("model.int8.onnx"));
        let mut tar = tar::Builder::new(bzip2::write::BzEncoder::new(std::fs::File::create(&archive).unwrap(), bzip2::Compression::fast()));
        for name in ["run.sh", "model.onnx", "model.int8.onnx"] {
            let mut head = tar::Header::new_gnu();
            head.set_size(name.len() as u64);
            tar.append_data(&mut head, format!("{SEG}/{name}"), name.as_bytes()).unwrap();
        }
        tar.into_inner().unwrap().finish().unwrap();
        unpack(&archive, &dst).unwrap();
        assert!(std::fs::read(&dst).unwrap() == b"model.int8.onnx" && !archive.exists() && std::fs::read_dir(dst.parent().unwrap()).unwrap().count() == 1);
    }

    /// Сервер с докачкой, который обрывает первые cuts ответов на середине.
    fn server(data: Vec<u8>, mut cuts: usize) -> String {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/файл", l.local_addr().unwrap());
        std::thread::spawn(move || for mut s in l.incoming().flatten() {
            let from = BufReader::new(&s).lines().map_while(Result::ok).take_while(|l| !l.is_empty())
                .filter_map(|l| l.to_lowercase().strip_prefix("range: bytes=")?.trim_end_matches('-').parse::<usize>().ok()).last();
            if from.is_some_and(|f| f >= data.len()) {
                write!(s, "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", data.len()).unwrap();
                continue;
            }
            let body = &data[from.unwrap_or(0)..];
            let head = if from.is_some() { "206 Partial Content" } else { "200 OK" };
            write!(s, "HTTP/1.1 {head}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len()).unwrap();
            let n = if cuts > 0 { cuts -= 1; body.len() / 2 } else { body.len() };
            s.write_all(&body[..n]).ok();
        });
        url
    }

    #[test]
    fn a_cut_download_goes_on_and_a_wrong_file_is_refused() {
        let data: Vec<u8> = (0..700_000u32).map(|i| (i * 7 % 251) as u8).collect();
        let sha: String = Sha256::digest(&data).iter().map(|b| format!("{b:02x}")).collect();
        let d = crate::testing::folder("models");
        let (dst, part) = (d.join("м.gguf"), d.join("м.gguf.part"));
        let mut most = 0;
        assert!(download(&server(data.clone(), 1), &dst, &is(&sha), &mut |n| { most = n; true }).unwrap());
        assert_eq!((std::fs::read(&dst).unwrap() == data, most, part.exists()), (true, 700_000, false));
        std::fs::rename(&dst, &part).unwrap(); // программа закрылась перед последним шагом: скачивать нечего
        assert!(download(&server(data.clone(), 0), &dst, &is(&sha), &mut |_| true).unwrap() && std::fs::read(&dst).unwrap() == data);
        std::fs::write(&part, [&data[..], b"junk"].concat()).unwrap(); // длиннее настоящего: заново
        assert!(download(&server(data.clone(), 0), &dst, &is(&sha), &mut |_| true).unwrap() && std::fs::read(&dst).unwrap() == data);
        // отменили: скачанное остаётся и потом докачивается
        let other = d.join("д.gguf");
        assert!(!download(&server(data.clone(), 0), &other, &is(&sha), &mut |n| n < 100_000).unwrap());
        assert!(!other.exists() && places::with_suffix(&other, ".part").exists());
        assert!(download(&server(data.clone(), 0), &other, &is(&sha), &mut |_| true).unwrap() && std::fs::read(&other).unwrap() == data);
        // отмена слышна и без связи: никто не отвечает
        let t = std::time::Instant::now();
        assert!(!download("http://127.0.0.1:9/", &d.join("н"), &is(&sha), &mut |_| false).unwrap() && t.elapsed().as_secs() < 10);
        let bad = d.join("п.gguf");
        assert!(download(&server(vec![1; 5000], 0), &bad, &is(&sha), &mut |_| true).unwrap_err().to_string().contains("не совпал"));
        let busy = d.join("занят");
        assert!(download(&server(data.clone(), 0), &busy, &|_| bail!("файл занят"), &mut |_| true).is_err()); // не прочитался – скачанное цело
        assert!(!busy.exists() && std::fs::read(places::with_suffix(&busy, ".part")).unwrap() == data);
        assert!(!bad.exists() && !places::with_suffix(&bad, ".part").exists());
    }
}
