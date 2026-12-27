//! Очередь окна и поток, который распознаёт записи по порядку.
//! Состояние записи не хранится, а каждый раз выясняется по файлам рядом с ней.
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Instant;

use anyhow::{anyhow, Result};
use serde_json::{json, Value};

use crate::people::same_name;
use crate::pipeline::{self, Job, Options, Report, Runner, Stop};
use crate::progress::Progress;
use crate::rename::{self, RenameError};
use crate::results::{self, Res, AUTO, PARTIAL, REVIEW, SPEAKERS, TEXT};
use crate::tools::{Real, Tools};
use crate::{asr, estimate, live, models, places};

/// Событие в окно.
pub type Emit = Arc<dyn Fn(Value) + Send + Sync>;

#[derive(Debug, Clone, PartialEq)]
pub struct Item {
    pub path: PathBuf,
    pub id: String,
    pub clusters: i64,
    pub people: Vec<String>,
    pub expected: Vec<String>, // участники из панели диктофона: только для «не найден»
    pub duration: Option<f64>,
    pub restart: bool,
    pub pending_name: String, // новое имя, когда распознавание этой записи закончится
    pub error: String,
    pub rename_error: String,
    pub speakers: Option<bool>, // своя настройка «Спикеры»; None – общая очереди
    pub wave: String,           // рисунок громкости (audio::shape), пока запись не готова
}

impl Item {
    pub fn new(path: PathBuf) -> Self {
        static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let time = results::seconds(std::time::SystemTime::now()) * 1e3;
        let id = format!("{:08x}", (time as u64 as u32).wrapping_mul(2654435761).wrapping_add(N.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
        Self { path, id, clusters: -1, people: vec![], expected: vec![], duration: None, restart: false, pending_name: String::new(),
               error: String::new(), rename_error: String::new(), speakers: None, wave: String::new() }
    }

    fn json(&self) -> Value {
        json!({"path": self.path.to_string_lossy(), "id": self.id, "clusters": self.clusters, "people": self.people, "expected": self.expected,
               "duration": self.duration, "restart": self.restart, "pending_name": self.pending_name, "error": self.error,
               "rename_error": self.rename_error, "speakers": self.speakers, "wave": self.wave})
    }

    /// Чужое значение в файле (правили руками, старая версия) – по умолчанию.
    fn read(v: &Value) -> Option<Self> {
        let mut i = Self::new(v["path"].as_str()?.into());
        let text = |k: &str| v[k].as_str().unwrap_or("").to_string();
        let list = |k: &str| v[k].as_array().into_iter().flatten().filter_map(|p| Some(p.as_str()?.to_string())).collect();
        if !text("id").is_empty() {
            i.id = text("id");
        }
        (i.clusters, i.people, i.expected) = (v["clusters"].as_i64().unwrap_or(-1), list("people"), list("expected"));
        (i.duration, i.restart, i.speakers) = (v["duration"].as_f64(), v["restart"] == true, v["speakers"].as_bool());
        (i.pending_name, i.error, i.rename_error, i.wave) = (text("pending_name"), text("error"), text("rename_error"), text("wave"));
        Some(i)
    }

    fn uses_speakers(&self, o: &Options) -> bool {
        self.speakers.unwrap_or(o.speakers)
    }

    fn job(&self, o: &Options) -> Job {
        Job { recording: self.path.clone(), clusters: self.clusters, people: self.people.clone(), restart: self.restart, speakers: self.uses_speakers(o),
              tag: o.tag(), lang: o.lang.clone() }
    }
}

fn options_json(o: &Options) -> Value {
    json!({"asr": o.asr, "device": o.device, "model": o.model, "lang": o.lang, "speakers": o.speakers, "threads": o.threads,
           "threshold": o.threshold, "voice_sim": o.voice_sim})
}

/// Изменения настроек; чужое значение не меняет ничего.
fn change_options(o: &mut Options, v: &Value) {
    let key = Options { asr: v["asr"].as_str().unwrap_or("").into(), model: v["model"].as_str().map(String::from), ..Default::default() }.tag();
    if let Some(m) = models::get(&key) {
        o.choose(m);
    }
    let code = |l: &&str| *l == "auto" || (2..=3).contains(&l.len()) && l.bytes().all(|b| b.is_ascii_lowercase());
    if let Some(l) = v["lang"].as_str().filter(code).filter(|l| models::get(&o.tag()).is_some_and(|m| m.speaks(l))) {
        o.lang = l.into();
    }
    if v["device"].as_str().is_some_and(|d| ["cpu", "vulkan"].contains(&d)) {
        o.device = v["device"].as_str().unwrap().into();
    }
    o.speakers = v["speakers"].as_bool().unwrap_or(o.speakers);
    o.threads = v["threads"].as_u64().map_or(o.threads, |n| n as usize);
    o.threshold = v["threshold"].as_f64().unwrap_or(o.threshold);
    o.voice_sim = v["voice_sim"].as_f64().unwrap_or(o.voice_sim);
}

// ---------------------------------------------------------------- список записей

pub struct List {
    pub items: Vec<Item>,
    pub opts: Options,
}

pub struct Queue {
    list: Mutex<List>,
    pub(crate) adding: Mutex<()>, // добавляют по одному: иначе одна запись, брошенная дважды, встала бы в очередь два раза
    tools: Arc<dyn Tools>,
    trouble: String,
    keep: bool, // прежний файл очереди не прочитался и не скопировался: не писать поверх
}

#[derive(Default)]
pub struct Added {
    pub items: Vec<Item>,
    pub duplicates: Vec<String>,
    pub unsupported: Vec<String>,
    pub missing: Vec<String>,
    pub failed: Vec<String>,
}

fn same(a: &Path, b: &Path) -> bool {
    a.to_string_lossy().to_lowercase() == b.to_string_lossy().to_lowercase()
        || matches!((a.canonicalize(), b.canonicalize()), (Ok(a), Ok(b)) if a == b)
}

/// Записи папки со вложенными; дорожки идущей записи диктофона (.part.wav) – мимо.
fn media_files(d: &Path) -> Vec<PathBuf> {
    let mut all: Vec<PathBuf> = std::fs::read_dir(d).into_iter().flatten().flatten().map(|e| e.path()).collect();
    all.sort();
    all.into_iter().flat_map(|p| {
        if p.is_dir() { media_files(&p) }
        else if results::is_media(&p) && !results::name(&p).to_lowercase().ends_with(".part.wav") { vec![p] }
        else { vec![] }
    }).collect()
}

impl Queue {
    pub fn load() -> Self {
        Self::with(Arc::new(Real))
    }

    pub fn with(tools: Arc<dyn Tools>) -> Self {
        let mut opts = Options::default();
        let (mut items, mut trouble, mut keep) = (vec![], String::new(), false);
        match places::read_json(&places::queue()) {
            Ok(None) => {}
            Ok(Some(data)) if data["version"] == 1 => {
                change_options(&mut opts, &data["options"]);
                items = data["items"].as_array().into_iter().flatten().filter_map(Item::read).collect();
            }
            _ => trouble = match places::set_aside(&places::queue()) { // испорчена или от другой версии
                Ok(copy) => format!("Очередь не прочиталась и начата заново. Записи и расшифровки целы – добавьте их снова. Прежняя очередь – в файле «{copy}»"),
                Err(e) => {
                    keep = true;
                    format!("Очередь не прочиталась ({e}): изменения в ней не сохранятся, перезапустите программу")
                }
            },
        }
        Self { list: Mutex::new(List { items, opts }), adding: Default::default(), tools, trouble, keep }
    }

    /// Что случилось с очередью при запуске ("" – ничего).
    pub fn trouble(&self) -> &str {
        &self.trouble
    }

    pub fn lock(&self) -> MutexGuard<'_, List> {
        self.list.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn opts(&self) -> Options {
        self.lock().opts.clone()
    }

    pub fn get(&self, id: &str) -> Option<Item> {
        self.lock().items.iter().find(|i| i.id == id).cloned()
    }

    /// Изменить список и сохранить – под одним замком: окно и поток распознавания сохраняют одновременно.
    pub fn change<T>(&self, change: impl FnOnce(&mut List) -> T) -> T {
        let mut l = self.lock();
        let out = change(&mut l);
        if self.keep {
            return out;
        }
        let data = json!({"version": 1, "options": options_json(&l.opts), "items": l.items.iter().map(Item::json).collect::<Vec<_>>()});
        places::write_whole(&places::queue(), &places::pretty(&data)).ok(); // не сохранилась – живёт в памяти до следующей попытки
        out
    }

    pub fn edit(&self, id: &str, change: impl FnOnce(&mut Item)) {
        self.change(|l| l.items.iter_mut().find(|i| i.id == id).map(change));
    }

    pub fn set_options(&self, changes: &Value) {
        self.change(|l| change_options(&mut l.opts, changes));
    }

    /// Добавить записи: каждая – в свою папку. first – в начало очереди; speakers – своя настройка «Спикеры».
    pub fn add(&self, paths: &[PathBuf], first: bool, speakers: Option<bool>) -> Added {
        // по одному: две копии одной записи не разойдутся по двум папкам. Записи диктофона копировать не надо – не ждёт чужих файлов
        let copies = paths.iter().any(|p| !p.is_file() || !results::placed(p));
        let _one = copies.then(|| self.adding.lock().unwrap_or_else(|e| e.into_inner()));
        let mut out = Added::default();
        let mut files = vec![];
        for p in paths {
            if p.is_dir() { files.extend(media_files(p)); }
            else if !results::is_media(p) { out.unsupported.push(results::name(p)); }
            else if p.is_file() { files.push(p.clone()); }
            else { out.missing.push(results::name(p)); }
        }
        for p in files {
            let known = |q: &Path| self.lock().items.iter().any(|i| same(q, &i.path) || same(&p, &i.path));
            let placed = results::home_of(&p).and_then(|home| if known(&home) { Ok(None) } else { results::place(&p).map(Some) });
            match placed {
                Err(e) => out.failed.push(format!("{} ({e})", results::name(&p))),
                Ok(None) => out.duplicates.push(results::name(&p)),
                Ok(Some(home)) => {
                    let mut item = Item::new(std::path::absolute(&home).unwrap_or(home));
                    (item.duration, item.speakers) = (self.tools.duration(&item.path), speakers);
                    let at = if first { out.items.len() } else { usize::MAX };
                    let free = self.change(|l| {
                        let free = !l.items.iter().any(|i| same(&i.path, &item.path));
                        if free {
                            l.items.insert(at.min(l.items.len()), item.clone());
                        }
                        free
                    });
                    if free { out.items.push(item); } else { out.duplicates.push(results::name(&p)); }
                }
            }
        }
        out
    }

    /// -> (запись, её место), чтобы вернуть.
    pub fn remove(&self, id: &str) -> Option<(Item, usize)> {
        self.change(|l| l.items.iter().position(|i| i.id == id).map(|at| (l.items.remove(at), at)))
    }

    pub fn restore(&self, item: Item, at: usize) -> bool {
        self.change(|l| {
            let free = !l.items.iter().any(|i| i.id == item.id || same(&i.path, &item.path));
            if free {
                l.items.insert(at.min(l.items.len()), item);
            }
            free
        })
    }

    pub fn move_to(&self, id: &str, at: usize) {
        self.change(|l| {
            if let Some(from) = l.items.iter().position(|i| i.id == id) {
                let item = l.items.remove(from);
                l.items.insert(at.min(l.items.len()), item);
            }
        });
    }

    pub fn set_clusters(&self, id: &str, n: i64) -> String {
        let Some(item) = self.get(id) else { return "Записи больше нет в очереди".into() };
        if n != -1 && n < 1 {
            return "Участников не меньше одного".into();
        }
        if n != -1 && n < item.people.len() as i64 {
            return format!("На записи уже {} человек – уберите лишних", item.people.len());
        }
        self.edit(id, |i| i.clusters = n);
        String::new()
    }

    pub fn add_person(&self, id: &str, name: &str) -> String {
        let Some(item) = self.get(id) else { return "Записи больше нет в очереди".into() };
        if item.people.iter().any(|p| p == name) {
            return format!("{name} уже в этой записи");
        }
        if item.clusters != -1 && item.people.len() as i64 >= item.clusters {
            return format!("Участников {} – сначала увеличьте число", item.clusters);
        }
        self.edit(id, |i| i.people.push(name.into()));
        String::new()
    }

    /// Человека переименовали или его голос удалили (new – None): поправить во всех записях.
    pub fn rename_person(&self, old: &str, new: Option<&str>) {
        let fixed = |l: &[String]| l.iter().filter_map(|p| if p == old { new.map(String::from) } else { Some(p.clone()) }).collect();
        self.change(|l| for i in &mut l.items {
            i.people = fixed(&i.people);
            if new.is_some() { // а без голоса человек в записи всё равно был
                i.expected = fixed(&i.expected);
            }
        });
    }
}

// ---------------------------------------------------------------- состояние записи по файлам

const WAITING: [&str; 3] = ["queued", "paused", "error"];

/// Почему участников записи сейчас менять нельзя ("" – можно).
fn people_block(item: &Item, state: &str, o: &Options) -> &'static str {
    match state {
        "running" => "Запись уже распознаётся",
        "done" => "Запись готова – участников меняют в «Правках»",
        s if !WAITING.contains(&s) => "Участников меняют, пока запись ждёт в очереди",
        _ if !item.uses_speakers(o) => "Включите «Спикеры» у записи",
        _ => "",
    }
}

/// Готовые расшифровки записи, новые первыми.
fn versions(recording: &Path) -> Vec<Value> {
    if !recording.exists() {
        return vec![];
    }
    let when = |r: &Res| [TEXT, SPEAKERS].iter().filter_map(|k| r.path(k).metadata().ok()?.modified().ok()).map(results::seconds).fold(0.0, f64::max);
    let mut out: Vec<Value> = results::find(recording.parent().unwrap(), &results::stem(recording), TEXT).iter()
        .filter(|r| pipeline::text_complete(&r.path(TEXT))).map(|r| json!({"tag": r.tag, "when": when(r), "review": r.path(AUTO).exists()})).collect();
    out.sort_by(|a, b| b["when"].as_f64().unwrap().total_cmp(&a["when"].as_f64().unwrap()));
    out
}

/// Кто говорит в готовой расшифровке, по её шапке «- Имя: 00:01:23 речи».
fn found(p: &Path) -> Vec<String> {
    let text = std::fs::read_to_string(p).unwrap_or_default();
    text.lines().skip(1).skip_while(|l| l.is_empty()).map_while(|l| l.strip_prefix("- ")).map(|l| l.split(": ").next().unwrap().to_string()).collect()
}

/// Их номера в расшифровке – по ним цвета, как в «Правках». Людей без реплик в шапке нет, а номер у них есть.
fn numbers(res: &Res, found: &[String]) -> Vec<usize> {
    let mut files: Vec<_> = [REVIEW, AUTO].iter().map(|k| res.path(k)).filter_map(|p| Some((p.metadata().ok()?.modified().ok()?, p))).collect();
    files.sort_by(|a, b| b.0.cmp(&a.0)); // распознали заново – правки старше
    files.iter().find_map(|(_, p)| {
        let (names, mut from) = (people_of(p)?, 0);
        found.iter().map(|n| {
            from += names[from..].iter().position(|x| x == n)? + 1;
            Some(from - 1)
        }).collect()
    }).unwrap_or_else(|| (0..found.len()).collect())
}

/// Люди из файла расшифровки. Они записаны перед репликами: весь файл – а в нём каждое слово – для этого не читать.
fn people_of(p: &Path) -> Option<Vec<String>> {
    let mut head = vec![];
    std::fs::File::open(p).ok()?.take(1 << 16).read_to_end(&mut head).ok()?;
    let head = String::from_utf8_lossy(&head);
    let list = head.split_once("\"speakers\":")?.1;
    let list: Value = serde_json::Deserializer::from_str(list).into_iter().next()?.ok()?;
    list.as_array()?.iter().map(|s| Some(s["name"].as_str()?.trim().to_string())).collect()
}

/// Отмечены на записи, но в готовой расшифровке их нет.
fn lost(item: &Item, found: &[String]) -> Vec<String> {
    let mut out: Vec<String> = vec![];
    for p in item.people.iter().chain(&item.expected).filter(|_| !found.is_empty()) {
        if !found.iter().chain(&out).any(|f| same_name(f, p)) {
            out.push(p.clone());
        }
    }
    out
}

// ---------------------------------------------------------------- поток распознавания

#[derive(Default)]
struct State {
    busy: bool,
    running: Option<String>, // id записи в работе
    stop: Option<Arc<Stop>>,
    stop_after: bool,
    stopping: bool,
    paused: bool, // «Пауза» пользователя
    held: bool,   // держит диктофон: «Продолжить» её не снимает
}

impl State {
    fn paused(&self) -> bool {
        (self.paused || self.held) && self.busy
    }
}

pub struct Worker {
    pub queue: Arc<Queue>,
    emit: Emit,
    tools: Arc<dyn Tools>,
    state: Mutex<State>,
    runner: Mutex<Option<(Options, Runner)>>, // модель – одна на очередь
    /// Голоса: распознавание их читает, применение правок пишет – не одновременно.
    pub files: Mutex<()>,
    pub wave: Wave,
}

/// Волна для плеера: считается одна за раз и уступает файл записи тому, кому он нужен – ffmpeg открывает его так, что
/// переименовать нельзя.
#[derive(Default)]
pub struct Wave {
    one: Mutex<()>,
    off: AtomicUsize,
}

impl Wave {
    pub fn count(&self) -> MutexGuard<'_, ()> {
        self.one.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn unwanted(&self) -> bool {
        self.off.load(Ordering::Relaxed) > 0
    }

    /// Пока это держат, волна не считается.
    fn pause(&self) -> MutexGuard<'_, ()> {
        self.off.fetch_add(1, Ordering::Relaxed);
        let one = self.count();
        self.off.fetch_sub(1, Ordering::Relaxed);
        one
    }

    /// Больше не считать.
    pub fn close(&self) {
        self.off.fetch_add(1, Ordering::Relaxed);
        drop(self.count());
    }
}

/// Ход прогона: тот же .progress.txt, что у командной строки, и события окну (доля – не чаще 4 раз в секунду).
struct Events<'a> {
    id: &'a str,
    queue: &'a Queue,
    file: Progress,
    emit: &'a Emit,
    sent: Option<Instant>,
}

impl Report for Events<'_> {
    fn stage(&mut self, name: &str) {
        self.file.stage(name);
        self.sent = None;
        (self.emit)(json!({"type": "stage", "id": self.id, "stage": name, "index": self.file.index}));
    }
    fn update(&mut self, done: f64, total: f64, what: &str) {
        self.file.update(done, total, what);
        if done <= 0.0 || done >= total || self.sent.is_none_or(|t| t.elapsed().as_millis() >= 250) {
            self.sent = Some(Instant::now());
            (self.emit)(json!({"type": "progress", "id": self.id, "frac": if total > 0.0 { done / total } else { 0.0 }, "what": what}));
        }
    }
    fn note(&mut self, text: &str) {
        (self.emit)(json!({"type": "note", "id": self.id, "text": text}));
    }
    fn wave(&mut self, shape: String) {
        self.queue.edit(self.id, |i| i.wave = shape.clone());
        (self.emit)(json!({"type": "wave", "id": self.id, "wave": shape}));
    }
    fn end(&mut self, text: &str) {
        self.file.end(text);
    }
    fn fail(&mut self, error: &str) {
        self.file.fail(error);
    }
}

impl Worker {
    pub fn new(queue: Arc<Queue>, emit: Emit) -> Arc<Self> {
        let tools = queue.tools.clone();
        Arc::new(Self { queue, emit, tools, state: Default::default(), runner: Mutex::new(None), files: Mutex::new(()), wave: Default::default() })
    }

    // сбой внутри распознавания не должен запереть очередь до перезапуска: замки берутся и после него
    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn runner(&self) -> MutexGuard<'_, Option<(Options, Runner)>> {
        self.runner.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn busy(&self) -> bool {
        self.state().busy
    }

    pub fn running(&self) -> Option<String> {
        self.state().running.clone()
    }

    pub fn held(&self) -> bool {
        self.state().held
    }

    // ---------------------------------------------------------------- кнопки

    pub fn start(self: &Arc<Self>) -> bool {
        let mut s = self.state();
        if s.busy {
            return false;
        }
        (s.busy, s.stop_after, s.stopping, s.paused) = (true, false, false, false);
        let me = self.clone();
        places::spawn(move || {
            if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| me.work())).is_err() {
                (me.emit)(json!({"type": "fatal", "text": "Очередь остановилась из-за ошибки в программе"}));
            }
            {
                let mut s = me.state();
                (s.busy, s.running, s.stop) = (false, None, None);
            }
            (me.emit)(json!({"type": "idle"}));
        });
        true
    }

    fn set(&self, change: impl FnOnce(&mut State)) {
        let (was, now, running) = {
            let mut s = self.state();
            let was = s.paused();
            change(&mut s);
            if let Some(stop) = &s.stop {
                stop.pause(s.paused || s.held);
            }
            (was, s.paused(), s.running.clone())
        };
        if was != now {
            (self.emit)(json!({"type": if now { "paused" } else { "resumed" }, "id": running}));
        }
    }

    pub fn pause(&self) {
        self.set(|s| s.paused = s.busy);
    }

    pub fn resume(&self) {
        self.set(|s| s.paused = false);
    }

    /// Подержать очередь (текст на ходу), не трогая «Паузу» пользователя.
    pub fn hold(&self, on: bool) {
        self.set(|s| s.held = on);
    }

    pub fn stop_now(&self) {
        let mut s = self.state();
        s.stopping = true;
        if let Some(stop) = &s.stop {
            stop.now();
        }
    }

    pub fn set_stop_after(&self, on: bool) {
        self.state().stop_after = on;
    }

    /// Выгрузить модель: сменилась папка моделей или модель удаляют. false – очередь идёт.
    pub fn reset(&self) -> bool {
        let s = self.state();
        if !s.busy {
            *self.runner() = None;
        }
        !s.busy
    }

    // ---------------------------------------------------------------- переименование

    pub fn rename(&self, id: &str, name: &str) -> Result<Value, RenameError> {
        let gone = || RenameError { text: "Записи больше нет в очереди".into(), busy: false };
        let _free = self.wave.pause();
        let s = self.state(); // поток не возьмёт запись в работу посреди переименования
        let item = self.queue.get(id).ok_or_else(gone)?;
        if s.running.as_deref() == Some(id) { // результаты пишутся под старым именем: после конца распознавания
            let bad = rename::check(&rename::stem_of(&item.path, name));
            if !bad.is_empty() {
                return Err(RenameError { text: bad, busy: false });
            }
            self.queue.edit(id, |i| (i.pending_name, i.rename_error) = (name.into(), String::new()));
            return Ok(json!({"pending": name}));
        }
        let new = rename::rename(&item.path, name)?;
        self.queue.edit(id, |i| (i.path, i.pending_name, i.rename_error) = (new.clone(), String::new(), String::new()));
        Ok(json!({"path": new.to_string_lossy()}))
    }

    pub fn cancel_rename(&self, id: &str) {
        self.queue.edit(id, |i| (i.pending_name, i.rename_error) = (String::new(), String::new()));
    }

    fn apply_pending(&self, id: &str) {
        let Some(item) = self.queue.get(id).filter(|i| !i.pending_name.is_empty()) else { return };
        let free = self.wave.pause();
        let event = match rename::rename(&item.path, &item.pending_name) {
            Ok(new) => {
                self.queue.edit(id, |i| (i.path, i.pending_name, i.rename_error) = (new.clone(), String::new(), String::new()));
                json!({"type": "renamed", "id": id, "path": new.to_string_lossy()})
            }
            Err(e) => {
                self.queue.edit(id, |i| {
                    i.rename_error = e.text.clone();
                    if !e.busy { // занят – можно повторить тем же именем
                        i.pending_name.clear();
                    }
                });
                json!({"type": "rename_error", "id": id, "text": e.text, "busy": e.busy})
            }
        };
        drop(free);
        (self.emit)(event);
    }

    // ---------------------------------------------------------------- состояние записей

    fn status(&self, item: &Item, o: &Options, running: Option<&str>, paused: bool) -> Value {
        if running == Some(&item.id) {
            return json!({"state": "running", "paused": paused});
        }
        if !item.path.exists() {
            return json!({"state": "missing", "error": "Файл записи не найден"});
        }
        let job = item.job(o);
        let ready = |tag: &str| {
            let res = Res::of(&item.path, tag);
            let found = found(&res.path(SPEAKERS));
            json!({"state": "done", "result": tag, "numbers": numbers(&res, &found), "found": found})
        };
        // ошибка, после которой осталось место, – из прогона поверх прежнего результата: он готов, а новый – нет
        let broken = !item.error.is_empty() && Res::of(&item.path, &job.tag).path(PARTIAL).exists();
        if !item.restart && !broken && pipeline::done(&job) {
            return ready(&o.tag());
        }
        if !item.error.is_empty() { // раньше места остановки: такую запись очередь сама не берёт
            return json!({"state": "error", "error": item.error});
        }
        let why = match pipeline::resumable(&job) {
            Ok(t) => return json!({"state": "paused", "pos": t.pos, "total": t.spans.last().map_or(item.duration.unwrap_or(0.0), |s| s.1)}),
            Err(why) => why,
        };
        if !item.restart { // распознана другой моделью: тоже готова
            if let Some(v) = versions(&item.path).iter().find(|v| v["review"] == true || !job.speakers) {
                return ready(v["tag"].as_str().unwrap());
            }
        }
        json!({"state": "queued", "note": why})
    }

    fn state_of(&self, item: &Item) -> Value {
        let (running, paused) = { let s = self.state(); (s.running.clone(), s.paused()) };
        self.status(item, &self.queue.opts(), running.as_deref(), paused)
    }

    /// Поменять участников записи, если можно, иначе – почему нельзя.
    pub fn change_people(&self, id: &str, change: impl FnOnce() -> String) -> String {
        let s = self.state(); // поток не возьмёт запись в работу между проверкой и правкой
        let Some(item) = self.queue.get(id) else { return "Записи больше нет в очереди".into() };
        let o = self.queue.opts();
        let st = self.status(&item, &o, s.running.as_deref(), false);
        let block = people_block(&item, st["state"].as_str().unwrap(), &o);
        if block.is_empty() { change() } else { block.into() }
    }

    /// Нужны ли модели разметки: спикеры нужны хоть одной ждущей записи (нет таких – по общей настройке).
    pub fn needs_speakers(&self) -> bool {
        let (items, o) = { let l = self.queue.lock(); (l.items.clone(), l.opts.clone()) };
        let waiting: Vec<&Item> = items.iter().filter(|i| WAITING.contains(&self.state_of(i)["state"].as_str().unwrap())).collect();
        if waiting.is_empty() { o.speakers } else { waiting.iter().any(|i| i.uses_speakers(&o)) }
    }

    /// Готовый результат записи: этой модели (tag) или той, что показана в списке.
    pub fn result_of(&self, id: &str, tag: &str) -> Option<Res> {
        let item = self.queue.get(id)?;
        if !tag.is_empty() { // эта модель сейчас распознаёт запись: результат вот-вот заменится
            let busy = tag == self.queue.opts().tag() && self.running().as_deref() == Some(id);
            return (!busy).then(|| Res::of(&item.path, tag));
        }
        Some(Res::of(&item.path, self.state_of(&item)["result"].as_str()?))
    }

    /// Всё для отрисовки окна.
    pub fn snapshot(&self) -> Value {
        let (items, o) = { let l = self.queue.lock(); (l.items.clone(), l.opts.clone()) };
        let (busy, running, paused, user_paused, stop_after, stopping) = {
            let s = self.state();
            (s.busy, s.running.clone(), s.paused(), s.paused && s.busy, s.stop_after, s.stopping && s.busy)
        };
        let runs = estimate::load_runs();
        let (mut rows, mut total, mut waiting) = (vec![], 0.0, vec![]);
        for it in &items {
            let st = self.status(it, &o, running.as_deref(), paused);
            let state = st["state"].as_str().unwrap().to_string();
            let (v, speakers) = (versions(&it.path), it.uses_speakers(&o));
            let tags = |all: bool| v.iter().filter(|x| all || x["review"] == true).map(|x| x["tag"].clone()).collect::<Vec<_>>();
            let have: Vec<String> = st["found"].as_array().into_iter().flatten().filter_map(|n| Some(n.as_str()?.into())).collect();
            let mut row = it.json();
            let r = row.as_object_mut().unwrap();
            r.extend(st.as_object().unwrap().clone());
            r.extend(json!({"name": results::name(&it.path), "recognized": tags(true), "reviews": tags(false), "versions": v, "uses_speakers": speakers,
                            "people_block": people_block(it, &state, &o), "lost": if state == "done" { lost(it, &have) } else { vec![] }}).as_object().unwrap().clone());
            if WAITING.contains(&state.as_str()) {
                waiting.push(speakers);
            }
            if let Some(d) = it.duration.filter(|_| ["queued", "paused", "running"].contains(&state.as_str())) {
                let mut done = if state == "paused" { st["pos"].as_f64().unwrap() / st["total"].as_f64().unwrap().max(1e-9) } else { 0.0 };
                if state != "running" && !it.restart && o.tag() == asr::TAG { // текст на ходу уже прослушал эту часть
                    done = live::load(&it.path).map_or(done, |l| done.max(l.share(d)));
                }
                let (sec, basis) = estimate::estimate(d, &o.tag(), &o.device, speakers, it.clusters, done, &runs);
                r.insert("eta".into(), json!(sec.round()));
                if state != "running" {
                    r.insert("eta_basis".into(), json!(basis));
                    total += sec;
                }
            }
            rows.push(row);
        }
        json!({"options": options_json(&o), "items": rows, "eta_total": total.round(),
               "needs_speakers": if waiting.is_empty() { o.speakers } else { waiting.contains(&true) },
               "running": running, "busy": busy, "paused": paused, "user_paused": user_paused, "stop_after": stop_after, "stopping": stopping})
    }

    // ---------------------------------------------------------------- поток

    fn next(&self) -> Option<Item> {
        let (items, o) = { let l = self.queue.lock(); (l.items.clone(), l.opts.clone()) };
        items.into_iter().find(|i| i.error.is_empty() && ["queued", "paused"].contains(&self.status(i, &o, None, false)["state"].as_str().unwrap()))
    }

    fn work(&self) {
        let fatal = |e: anyhow::Error| (self.emit)(json!({"type": "fatal", "text": format!("{e:#}")}));
        if self.queue.opts().device != "cpu" && self.next().is_some() && !self.tools.card() { // вынули видеокарту, удалили драйвер
            self.queue.change(|l| l.opts.device = "cpu".into());
            (self.emit)(json!({"type": "queue", "message": "Видеокарта не найдена: распознаётся на процессоре"}));
        }
        let opts = self.queue.opts();
        let mut slot = self.runner();
        if slot.as_ref().is_none_or(|r| r.0 != opts) {
            *slot = None; // прежняя модель – из памяти до загрузки новой
            match places::models() {
                Ok(d) => *slot = Some((opts.clone(), Runner::with(opts.clone(), d, self.tools.clone()))),
                Err(e) => return fatal(e),
            }
        }
        let runner = &mut slot.as_mut().unwrap().1;
        loop {
            if self.next().is_none() {
                return;
            }
            if !runner.loaded() { // в первый раз или после сбоя
                crate::journal::write(&format!("Загружается {}, {}", opts.tag(), opts.device));
                (self.emit)(json!({"type": "loading"}));
                if let Err(e) = guarded(|| runner.load(), "Ошибка в программе: модель не загрузилась") {
                    return fatal(e);
                }
                (self.emit)(json!({"type": "loaded"}));
            }
            let Some(item) = self.next() else { return }; // после загрузки: за это время порядок могли сменить
            let stop = Arc::new(Stop::default());
            {
                let mut s = self.state();
                if s.stop_after || s.stopping {
                    return;
                }
                stop.pause(s.paused || s.held);
                (s.running, s.stop) = (Some(item.id.clone()), Some(stop.clone()));
            }
            // пока выбирали, запись могли переименовать, сменить участников или убрать; занятую уже не тронут
            let Some(item) = self.queue.get(&item.id) else { continue };
            (self.emit)(json!({"type": "start", "id": item.id}));
            let r = self.one(runner, &item, &opts, &stop);
            let event = match &r {
                Ok(o) => {
                    self.queue.edit(&item.id, |i| {
                        i.error.clear();
                        if o.stopped.is_empty() {
                            i.wave.clear();
                        }
                        i.restart &= !o.stopped.is_empty(); // «Заново» и «Стоп»: заново – и в следующий раз
                    });
                    json!({"type": if !o.stopped.is_empty() { "stopped" } else if o.skipped { "skipped" } else { "done" }, "id": item.id, "text": o.stopped, "people": o.people})
                }
                Err(e) => {
                    let text = format!("{e:#}");
                    self.queue.edit(&item.id, |i| i.error = text.clone());
                    json!({"type": "error", "id": item.id, "text": text})
                }
            };
            {
                let mut s = self.state();
                (s.running, s.stop) = (None, None);
            }
            (self.emit)(event);
            self.apply_pending(&item.id);
            if stop.requested() {
                return;
            }
        }
    }

    fn one(&self, runner: &mut Runner, item: &Item, o: &Options, stop: &Arc<Stop>) -> Result<pipeline::Outcome> {
        let mut item = item.clone();
        if item.path.exists() && !results::placed(&item.path) { // очередь прежней версии: запись – в свою папку
            item.path = results::place(&item.path)?;
            self.queue.edit(&item.id, |i| i.path = item.path.clone());
        }
        let (_files, job) = (self.files.lock().unwrap_or_else(|e| e.into_inner()), item.job(o));
        let stages = pipeline::stages(&job);
        (self.emit)(json!({"type": "stages", "id": item.id, "stages": stages}));
        let mut events = Events { id: &item.id, queue: &self.queue, file: Progress::new(&job.recording, stages), emit: &self.emit, sent: None };
        // сбой внутри одной записи не должен остановить очередь
        let r = guarded(|| runner.run(&job, stop, &mut events).map(Ok).or_else(|e| anyhow::Ok(Err(e))), "Ошибка в программе: запись не распозналась");
        r.unwrap_or_else(|e| {
            runner.unload();
            events.fail(&e.to_string());
            Err(e)
        })
    }

    pub fn retry(&self, id: &str) {
        self.queue.edit(id, |i| i.error.clear());
        if self.queue.get(id).is_some_and(|i| self.state_of(&i)["state"] == "done") { // есть расшифровка другой моделью: повторяют не ради неё
            self.queue.edit(id, |i| i.restart = true);
        }
    }

    /// «Заново»: с самого начала, даже если прошлое «Заново» остановили на полпути.
    pub fn restart(&self, id: &str) {
        if let Some(i) = self.queue.get(id).filter(|_| self.running().as_deref() != Some(id)) {
            std::fs::remove_file(Res::of(&i.path, &self.queue.opts().tag()).path(PARTIAL)).ok();
        }
        self.queue.edit(id, |i| (i.restart, i.error) = (true, String::new()));
    }

    /// Подождать, пока остановится: при закрытии окна.
    pub fn wait(&self, seconds: u64) {
        let t = Instant::now();
        while self.busy() && t.elapsed().as_secs() < seconds {
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
    }
}

/// Сбой (panic) – ошибкой с понятным текстом.
fn guarded<T>(run: impl FnOnce() -> Result<T>, text: &'static str) -> Result<T> {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(run)).unwrap_or_else(|_| Err(anyhow!(text)))
}
