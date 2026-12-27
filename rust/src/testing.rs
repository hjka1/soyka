//! Для тестов: своя папка данных и поддельные модель, звук, микрофон и сеть. Запись – 60 секунд речи в трёх кусках
//! («Раз.», «Два.», «Три.»), говорят двое. Любой шаг можно перехватить (on): остановить, задержать, сломать.
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{bail, Result};
use serde_json::{json, Value};

use crate::api::{Api, Dialogs};
use crate::chunks::Span;
use crate::pipeline::{Options, Report, Stop};
use crate::recorder::{Device, Devices};
use crate::queue::{Emit, Item, Queue, Worker};
use crate::results::{self, Res};
use crate::session::{Draft, Feed, Listen, Live, Setup};
use crate::speakers::{self, Ask, Roles, Said};
use crate::tools::{Engine, Pair, Tools};
use crate::{asr, models, places, Segment, Src, Word, SR};

/// Пустая папка теста внутри target\ (не во временной папке пользователя).
pub fn folder(name: &str) -> PathBuf {
    static TAKEN: Mutex<Vec<String>> = Mutex::new(vec![]);
    let mut taken = TAKEN.lock().unwrap_or_else(|e| e.into_inner());
    assert!(!taken.contains(&name.to_string()), "папка «{name}» уже у другого теста");
    taken.push(name.into());
    drop(taken);
    let d = Path::new(env!("CARGO_MANIFEST_DIR")).join("target").join("tests").join(name);
    std::fs::remove_dir_all(&d).ok();
    std::fs::create_dir_all(&d).unwrap();
    d
}

/// Папка теста со своими настройками, очередью и голосами.
pub fn home(name: &str) -> PathBuf {
    let d = folder(name);
    places::use_home(Some(d.join("данные")));
    d
}

/// «Скачать» модели: пустые файлы на своих местах.
pub fn have(keys: &[&str]) {
    for p in keys.iter().flat_map(|k| models::paths(k, &places::models().unwrap())) {
        results::write(&p, "м").unwrap();
    }
}

pub fn wait_for(what: &str, mut ready: impl FnMut() -> bool) {
    let t = Instant::now();
    while !ready() {
        assert!(t.elapsed() < Duration::from_secs(10), "не дождались: {what}");
        std::thread::sleep(Duration::from_millis(5));
    }
}

type Hook = Arc<dyn Fn(&str) -> Result<()> + Send + Sync>;

pub struct Fake {
    pub sec: Mutex<f64>,       // длина любой записи
    pub card: AtomicBool,      // есть видеокарта
    pub pair: AtomicBool,      // запись – с двумя дорожками
    pub by_voice: AtomicBool,  // текст на ходу подписывает по голосу
    pub print: Mutex<Vec<f32>>, // какой голос слышится
    pub talk: Mutex<Vec<Vec<f32>>>, // чьи голоса прозвучат, пока идёт текст на ходу
    pub feed: Mutex<String>,   // что ответит GitHub о последней версии
    pub setup: Mutex<Vec<u8>>, // её установщик
    pub installed: AtomicBool, // программа поставлена установщиком
    pub loud: Mutex<[f32; 2]>, // как громко звучат микрофон и звук компьютера
    pub unplugged: Mutex<Vec<&'static str>>, // какие устройства не подключены
    pub usual: Mutex<&'static str>, // что стало по умолчанию в Windows
    log: Mutex<Vec<String>>,
    hooks: Mutex<HashMap<&'static str, Hook>>,
}

pub const SPANS: [Span; 3] = [(0.0, 20.0), (21.0, 40.0), (41.0, 60.0)];
const TEXTS: [&str; 3] = ["Раз.", "Два.", "Три."];

impl Fake {
    pub fn new() -> Arc<Self> {
        Arc::new(Self { sec: Mutex::new(60.0), card: true.into(), pair: false.into(), by_voice: true.into(), print: Mutex::new(vec![1.0, 0.0]), talk: Default::default(), loud: Mutex::new([0.1; 2]), feed: Default::default(), setup: Default::default(), installed: true.into(), unplugged: Default::default(), usual: Default::default(),
                        log: Default::default(), hooks: Default::default() })
    }

    /// Что сделать на шаге: load, sound, speech, start, text (номер куска), wave, pair, roles, prints, mix, open, device (что открылось), sample, listen, hear, close, fetch, page, save.
    pub fn on(&self, step: &'static str, hook: impl Fn(&str) -> Result<()> + Send + Sync + 'static) {
        self.hooks.lock().unwrap().insert(step, Arc::new(hook));
    }

    pub fn off(&self, step: &str) {
        self.hooks.lock().unwrap().remove(step);
    }

    fn at(&self, step: &str, what: &str) -> Result<()> {
        self.log.lock().unwrap().push(format!("{step} {what}").trim().into());
        let hook = self.hooks.lock().unwrap().get(step).cloned();
        hook.map_or(Ok(()), |h| h(what))
    }

    /// Шаги этого вида по порядку; журнал после этого чист.
    pub fn took(&self, step: &str) -> Vec<String> {
        let all = std::mem::take(&mut *self.log.lock().unwrap());
        all.iter().filter_map(|l| (l == step).then(String::new).or_else(|| l.strip_prefix(&format!("{step} ")).map(String::from))).collect()
    }
}

/// Инструменты и модель держат одну и ту же подделку.
#[derive(Clone)]
pub struct Tool(pub Arc<Fake>);

struct FakeModel(Arc<Fake>, Option<String>);

pub fn segment(i: usize) -> Segment {
    let (a, b) = SPANS[i];
    Segment { start: a, end: b, text: TEXTS[i].into(), words: vec![Word { start: a, end: b, text: format!(" {}", TEXTS[i]) }], src: None }
}

impl Engine for FakeModel {
    fn start(&mut self, lang: &str, detected: Option<&str>) {
        self.1 = detected.map(String::from);
        self.0.at("start", &format!("{lang} {}", detected.unwrap_or("-"))).unwrap();
    }
    fn recognize(&mut self, _: &[f32], lo: f64, _: f64, stop: &Stop) -> Result<Option<Vec<Segment>>> {
        let i = SPANS.iter().position(|s| lo <= s.0 + 1.0).unwrap();
        self.0.at("text", &i.to_string())?;
        self.1 = Some("ru".into());
        Ok((!stop.requested()).then(|| vec![segment(i), Segment { text: String::new(), words: vec![], ..segment(i) }]))
    }
    fn detected(&self) -> Option<String> {
        self.1.clone()
    }
}

struct FakeListen(Arc<Fake>);

impl Listen for FakeListen {
    /// Слышал всё от первого куска до последнего, фраз – ни одной новой.
    fn start(&self, setup: Setup) -> Live {
        let (feed, rx) = Feed::new(setup.emit.clone());
        let fake = self.0.clone();
        fake.at("listen", if setup.prior.covered.is_empty() { "" } else { "дальше" }).unwrap();
        if let Some(v) = &setup.voices {
            fake.talk.lock().unwrap().drain(..).for_each(|e| { v.assign(e); });
        }
        let thread = places::spawn(move || {
            let mut heard: Vec<(Src, f64, f64)> = vec![];
            while let Ok(Some((src, block, pos))) = rx.recv() {
                let (a, b) = (pos as f64 / 48000.0, (pos + block.len()) as f64 / 48000.0);
                if let Err(e) = fake.at("hear", "") {
                    (setup.emit)(json!({"type": "live", "kind": "error", "text": e.to_string()}));
                    break;
                }
                match heard.iter_mut().find(|h| h.0 == src) { Some(h) => h.2 = b, None => heard.push((src, a, b)) }
            }
            fake.at("close", "").ok();
            Draft { phrases: vec![], covered: setup.prior.covered.into_iter().chain(heard).collect() }
        });
        Live { feed, thread }
    }
    fn by_voice(&self) -> bool {
        self.0.by_voice.load(Ordering::Relaxed)
    }
}

impl Tools for Tool {
    fn engine(&self, o: &Options, _: &Path) -> Result<Box<dyn Engine>> {
        self.0.at("load", &format!("{} {}", o.tag(), o.device))?;
        Ok(Box::new(FakeModel(self.0.clone(), None)))
    }
    fn card(&self) -> bool {
        self.0.card.load(Ordering::Relaxed)
    }
    fn duration(&self, _: &Path) -> Option<f64> {
        Some(*self.0.sec.lock().unwrap())
    }
    fn sound(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<Vec<f32>> {
        self.0.at("sound", &results::stem(rec))?;
        if cancel() {
            return Err(crate::audio::Cancelled.into());
        }
        Ok(vec![0.0; (*self.0.sec.lock().unwrap() * SR as f64) as usize])
    }
    fn wave(&self, rec: &Path, cancel: &dyn Fn() -> bool) -> Result<String> {
        self.0.at("wave", &results::stem(rec))?;
        if cancel() {
            return Err(crate::audio::Cancelled.into());
        }
        Ok("0z".into())
    }
    fn pair(&self, _: &Path, _: &dyn Fn() -> bool) -> Result<Option<Pair>> {
        self.0.at("pair", "")?;
        Ok(self.0.pair.load(Ordering::Relaxed).then(|| (vec![0.1; SR], vec![0.2; SR])))
    }
    fn mix(&self, parts: &[PathBuf], out: &Path, both: bool) -> Result<()> {
        self.0.at("mix", &format!("{} {both}", parts.len()))?;
        assert!(!both || results::name(&parts[0]).contains(".mic.")); // первая из двух – микрофон
        results::write(out, &format!("звук {}", out.display()))
    }
    fn speech(&self, _: &[f32], _: &Path, tick: &mut dyn FnMut(f64) -> bool) -> Result<Option<Vec<Span>>> {
        self.0.at("speech", "")?;
        let sec = *self.0.sec.lock().unwrap();
        Ok(tick(0.5).then(|| SPANS.into_iter().filter(|s| s.1 <= sec).collect()))
    }
    fn roles(&self, _: &[f32], words: &[(Word, Option<Src>)], ask: Ask, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Roles> {
        let me = ask.split.map_or("", |s| s.2);
        let hints: Vec<&str> = ask.hints.iter().map(|h| h.2.as_str()).collect();
        self.0.at("roles", &format!("участников {}, люди [{}], подсказки [{}], я «{me}»", ask.clusters, ask.people.join(", "), hints.join(", ")))?;
        for s in speakers::stages(ask.clusters) {
            report.stage(&s);
            if stop.wait() {
                return Err(crate::pipeline::Stopped.into());
            }
        }
        let names: Vec<String> = (0..2).map(|k| ask.people.get(k).cloned().unwrap_or_default()).collect();
        let said = words.iter().enumerate().map(|(i, w)| Said { word: w.0.clone(), spk: i % 2, sure: true }).collect();
        let turns = speakers::to_turns(said);
        let data = json!({"title": ask.title, "media": ask.media, "params": ask.params, "speakers": names.iter().map(|n| json!({"name": n})).collect::<Vec<_>>(),
            "turns": turns.iter().map(|t| json!({"spk": t.spk, "words": t.words.iter().map(|w| json!({"w": w.word.text, "s": w.word.start, "e": w.word.end, "sure": true})).collect::<Vec<_>>()})).collect::<Vec<_>>()});
        let learn = ask.people.iter().map(|p| (p.clone(), self.0.print.lock().unwrap().clone())).collect();
        Ok(Roles { text: speakers::render(&turns, &names, ask.title), data, people: 2, named: Default::default(), learn })
    }
    fn prints(&self, _: &[f32], spans: &[Vec<Span>], _: &Path, _: usize) -> Result<Vec<Option<Vec<f32>>>> {
        self.0.at("prints", &spans.len().to_string())?;
        Ok(spans.iter().map(|_| Some(self.0.print.lock().unwrap().clone())).collect())
    }
    fn listener(&self, _: &Path, _: usize) -> Result<Arc<dyn Listen>> {
        self.0.at("load", "на ходу")?;
        Ok(Arc::new(FakeListen(self.0.clone())))
    }
    /// По два устройства: mic-1 «Микрофон 1» – по умолчанию, mic-2; так же sys. Отключённое по умолчанию уступает второму.
    /// Третье, sys-3, есть, только когда оно по умолчанию.
    fn devices(&self, src: Src) -> Result<Devices> {
        let gone = self.0.unplugged.lock().unwrap();
        let all = if src == Src::Mic { [("mic-1", "Микрофон 1"), ("mic-2", "Микрофон 2")] } else { [("sys-1", "Динамики 1"), ("sys-2", "Динамики 2")] };
        let set = *self.0.usual.lock().unwrap();
        let third = (src == Src::Sys && set == "sys-3").then_some(("sys-3", "Динамики 3"));
        let list: Vec<Device> = all.into_iter().chain(third).filter(|d| !gone.contains(&d.0)).map(|d| Device { id: d.0.into(), name: d.1.into() }).collect();
        let Some(usual) = list.iter().find(|d| d.id == set).or(list.first()).map(|d| d.id.clone()) else { bail!("микрофон не найден") };
        Ok(Devices { list, usual })
    }
    fn capture(&self, src: Src, id: &str, stop: &AtomicBool, opened: &mut dyn FnMut(), put: &mut dyn FnMut(&[f32]) -> Result<()>) -> Result<()> {
        let name = if src == Src::Mic { "mic" } else { "sys" };
        self.0.at("open", name)?;
        let id = if id.is_empty() { self.devices(src)?.usual } else { id.into() };
        self.0.at("device", &id)?;
        opened();
        while !stop.load(Ordering::Relaxed) {
            if self.0.unplugged.lock().unwrap().iter().any(|d| *d == id) {
                bail!("устройство отключили");
            }
            put(&[self.0.loud.lock().unwrap()[(src == Src::Sys) as usize]; 480])?;
            self.0.at("sample", name)?;
            std::thread::sleep(Duration::from_millis(10));
        }
        Ok(())
    }
    fn fetch(&self, key: &str, models: &Path, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
        self.0.at("fetch", key)?;
        if !tick(100_000_000) {
            return Ok(false);
        }
        for p in models::paths(key, models) {
            results::write(&p, "м")?;
        }
        Ok(true)
    }
    fn page(&self, url: &str) -> Result<String> {
        self.0.at("page", url)?;
        Ok(self.0.feed.lock().unwrap().clone())
    }
    fn save(&self, url: &str, dst: &Path, check: &dyn Fn(&Path) -> Result<bool>, tick: &mut dyn FnMut(u64) -> bool) -> Result<bool> {
        self.0.at("save", url)?;
        let data = self.0.setup.lock().unwrap().clone();
        if !tick(data.len() as u64 / 2) {
            return Ok(false);
        }
        places::write_bytes(dst, &data)?;
        if !check(dst)? {
            std::fs::remove_file(dst)?;
            anyhow::bail!("файл не совпал с проверенным");
        }
        Ok(true)
    }
    fn installed(&self) -> bool {
        self.0.installed.load(Ordering::Relaxed)
    }
}

/// События окна, как их видит страница.
#[derive(Default, Clone)]
pub struct Events(Arc<Mutex<Vec<Value>>>);

impl Events {
    pub fn emit(&self) -> Emit {
        let e = self.0.clone();
        Arc::new(move |v| e.lock().unwrap().push(v))
    }
    pub fn all(&self) -> Vec<Value> {
        self.0.lock().unwrap().clone()
    }
    pub fn clear(&self) {
        self.0.lock().unwrap().clear();
    }
    /// События этих видов по порядку.
    pub fn of(&self, kinds: &[&str]) -> Vec<Value> {
        self.all().into_iter().filter(|e| kinds.contains(&e["type"].as_str().unwrap())).collect()
    }
}

/// Очередь с поддельной моделью.
pub struct Desk {
    pub dir: PathBuf,
    pub fake: Arc<Fake>,
    pub queue: Arc<Queue>,
    pub worker: Arc<Worker>,
    pub events: Events,
}

/// Файл записи: содержимое – имя, чтобы разные записи не сошли за одну.
pub fn recording(dir: &Path, name: &str) -> PathBuf {
    let p = dir.join(name);
    results::write(&p, name).unwrap();
    p
}

impl Desk {
    /// Модели скачаны, в очереди – эти записи.
    pub fn new(name: &str, files: &[&str]) -> Self {
        let (dir, fake, events) = (home(name), Fake::new(), Events::default());
        have(&[asr::TAG, models::ROLES]);
        let queue = Arc::new(Queue::with(Arc::new(Tool(fake.clone()))));
        let worker = Worker::new(queue.clone(), events.emit());
        let d = Self { dir, fake, queue, worker, events };
        for f in files {
            d.add(f);
        }
        d
    }

    pub fn add(&self, name: &str) -> Item {
        self.queue.add(&[recording(&self.dir, name)], false, None).items.remove(0)
    }

    pub fn id(&self, i: usize) -> String {
        self.queue.lock().items[i].id.clone()
    }

    pub fn item(&self, i: usize) -> Item {
        self.queue.lock().items[i].clone()
    }

    pub fn res(&self, i: usize) -> Res {
        Res::of(&self.item(i).path, &self.queue.opts().tag())
    }

    pub fn text(&self, i: usize, kind: &str) -> String {
        results::read_text(&self.res(i).path(kind)).unwrap_or_default()
    }

    /// «Начать» и дождаться конца.
    pub fn run(&self) {
        assert!(self.worker.start());
        self.idle();
    }

    pub fn idle(&self) {
        self.worker.wait(10);
        assert!(!self.worker.busy(), "очередь не остановилась");
    }

    pub fn row(&self, i: usize) -> Value {
        self.worker.snapshot()["items"][i].clone()
    }

    pub fn state(&self, i: usize) -> String {
        self.row(i)["state"].as_str().unwrap().into()
    }
}

/// Окно целиком, без самого окна: страница спрашивает – Api отвечает.
pub struct Window {
    pub dir: PathBuf,
    pub fake: Arc<Fake>,
    pub api: Arc<Api>,
    pub events: Events,
    pub folder: Arc<Mutex<Option<PathBuf>>>, // что выберут в окне выбора папки
}

struct Picks(Arc<Mutex<Option<PathBuf>>>);

impl Dialogs for Picks {
    fn files(&self) -> Vec<PathBuf> {
        vec![]
    }
    fn folder(&self, _: &Path) -> Option<PathBuf> {
        self.0.lock().unwrap().clone()
    }
    fn close(&self) {}
}

impl Window {
    /// Модели скачаны, очередь пуста.
    pub fn new(name: &str) -> Self {
        let dir = home(name);
        have(&[asr::TAG, models::ROLES]);
        Self::open(dir)
    }

    /// Открыть программу в этой папке данных (снова).
    pub fn open(dir: PathBuf) -> Self {
        let (fake, events, folder) = (Fake::new(), Events::default(), Arc::new(Mutex::new(None)));
        let api = Api::with(events.emit(), Box::new(Picks(folder.clone())), Arc::new(Tool(fake.clone()))).unwrap();
        Self { dir, fake, api, events, folder }
    }

    pub fn ask(&self, name: &str, args: Value) -> Value {
        self.api.call(name, args.as_array().unwrap().clone()).unwrap()
    }

    /// Добавить запись -> её id.
    pub fn add(&self, name: &str) -> String {
        self.api.add_paths(&[recording(&self.dir, name)]);
        self.items().last().unwrap()["id"].as_str().unwrap().into()
    }

    pub fn items(&self) -> Vec<Value> {
        self.ask("snapshot", json!([]))["items"].as_array().unwrap().clone()
    }

    pub fn res(&self, id: &str) -> Res {
        let path = self.items().iter().find(|i| i["id"] == id).unwrap()["path"].as_str().unwrap().to_string();
        Res::of(Path::new(&path), asr::TAG)
    }

    pub fn busy(&self) -> bool {
        self.ask("snapshot", json!([]))["busy"] == true
    }

    /// Распознать всю очередь.
    pub fn run(&self) {
        assert_eq!(self.ask("start", json!([])), "");
        wait_for("конец очереди", || !self.busy());
    }

    /// Очередь, застывшая в работе; отпустить – вернуть false в замок.
    pub fn hold_run(&self) -> Arc<AtomicBool> {
        let held = Arc::new(AtomicBool::new(true));
        let (h, at_work) = (held.clone(), Arc::new(AtomicBool::new(false)));
        let begun = at_work.clone();
        self.fake.on("text", move |_| { begun.store(true, Ordering::Relaxed); wait_for("отпустят распознавание", || !h.load(Ordering::Relaxed)); Ok(()) });
        assert_eq!(self.ask("start", json!([])), "");
        wait_for("распознавание", || at_work.load(Ordering::Relaxed));
        held
    }

    /// Последнее, что сказала вкладка «Правки».
    pub fn said(&self) -> String {
        self.events.of(&["review"]).iter().filter_map(|e| e["text"].as_str()).last().unwrap_or("").into()
    }
}

/// Файл открыт в другой программе: читать его можно, менять и удалять – нет (как у Word).
pub fn locked(p: &Path) -> std::fs::File {
    let mut o = std::fs::OpenOptions::new();
    #[cfg(windows)]
    std::os::windows::fs::OpenOptionsExt::share_mode(&mut o, 1);
    o.read(true).open(p).unwrap()
}

/// Ошибка из строки – для on.
pub fn broken(text: &str) -> Result<()> {
    bail!("{text}")
}
