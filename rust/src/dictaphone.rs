//! Диктофон окна (dictaphone.py): запись, текст на ходу, панель участников и передача готовой записи в очередь. Пока идёт
//! текст на ходу, очередь держится на паузе: её распознавание отняло бы процессор.
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::Duration;

use anyhow::Result;
use serde_json::{json, Value};

use crate::queue::{Emit, Queue, Worker};
use crate::recorder::{self, Recorder};
use crate::session::{self, Draft, Engine, Live, Setup};
use crate::voices::Voices;
use crate::{asr, cpu, models, people, places, speakers};

pub const HOLD: &str = "Очередь на паузе, пока идёт текст на ходу";

#[derive(Default)]
struct State {
    on: bool, // переключатель «Текст на ходу»
    engine: Option<Arc<Mutex<Engine>>>,
    by_voice: bool, // модели разметки скачаны: подписи по голосу
    loading: bool,
    error: String,
    recording: PathBuf,
    live: Option<Live>,          // сеанс текущей записи
    prior: Draft,                // прошлые сеансы этой записи
    voices: Option<Arc<Voices>>, // участники записи
}

pub struct Dictaphone {
    queue: Arc<Queue>,
    worker: Arc<Worker>,
    emit: Emit,
    start_queue: Box<dyn Fn() -> String + Send + Sync>, // «Начать» окна: скажет, если модель не скачана
    rec: Recorder,
    state: Mutex<State>,
    loaded: Condvar,
    closing: Mutex<()>, // сеанс закрывается по одному: «Стоп» дождётся того, кто уже закрывает
}

fn with(mut a: Value, k: &str, v: Value) -> Value {
    a[k] = v;
    a
}

impl Dictaphone {
    pub fn new(queue: Arc<Queue>, worker: Arc<Worker>, emit: Emit, start_queue: Box<dyn Fn() -> String + Send + Sync>) -> Arc<Self> {
        Arc::new(Self { queue, worker, emit, start_queue, rec: Default::default(), state: Default::default(), loaded: Default::default(), closing: Default::default() })
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    // ---------------------------------------------------------------- запись

    pub fn info(&self) -> Value {
        with(with(self.rec.state(), "available", recorder::available()), "live", json!(self.state().on))
    }

    pub fn now(&self) -> Value {
        self.rec.state()
    }

    pub fn source(&self, name: &str, on: bool) -> Value {
        self.rec.set_source(name, on);
        self.rec.state()
    }

    pub fn start(self: &Arc<Self>) -> Value {
        let mut trouble = String::new();
        if self.state().on { // модель – до записи, чтобы первые слова не потерялись
            trouble = self.ready();
            if !trouble.is_empty() { // встреча важнее текста на ходу: пишем без него
                self.state().on = false;
            }
        }
        match places::recordings().and_then(|d| self.rec.start(&d)) {
            Ok(p) => {
                let mut s = self.state();
                (s.recording, s.prior) = (p, Draft::default());
            }
            Err(e) => return json!({"error": format!("{e:#}")}),
        }
        if self.state().on {
            self.live_begin();
        }
        self.tell_voices();
        with(with(self.rec.state(), "live", json!(self.state().on)), "live_error", json!(trouble))
    }

    /// Сохранить запись и сразу распознать: первой в очереди, со своей настройкой «Спикеры».
    pub fn stop(self: &Arc<Self>, speakers: bool) -> Value {
        let saved = self.rec.stop();
        self.live_stop();
        let voices = self.state().voices.take(); // следующая запись – со своими участниками
        let path = match saved {
            Ok(p) => p,
            Err(e) => return json!({"error": format!("{e:#}")}),
        };
        session::stamp(&path);
        let added = self.queue.add(std::slice::from_ref(&path), true, Some(speakers)).items;
        let id = added.first().map_or(String::new(), |i| i.id.clone());
        if let Some((spoke, names)) = voices.and_then(|v| v.wanted()) {
            self.queue.edit(&id, |i| {
                if spoke > 1 { // участников поправили руками: их число
                    i.clusters = spoke;
                }
                i.expected = names; // кого не окажется в расшифровке – окно покажет «не найден»
            });
        }
        let message = if !id.is_empty() && !self.worker.busy() { (self.start_queue)() } else { String::new() };
        (self.emit)(json!({"type": "queue", "message": ""}));
        json!({"path": path, "id": id, "message": message})
    }

    /// Окно закрывается: записанное не теряется, черновой текст дописывается.
    pub fn close(self: &Arc<Self>) {
        if self.rec.recording() {
            self.rec.stop().ok(); // не свелось – дорожки остаются
        }
        self.live_stop();
    }

    // ---------------------------------------------------------------- текст на ходу

    /// Переключатель «Текст на ходу». Включили посреди записи – текст пойдёт с этого места.
    pub fn live_set(self: &Arc<Self>, on: bool) -> Value {
        if !on {
            self.state().on = false;
            self.live_stop();
            return json!({"on": false});
        }
        let d = match places::models() {
            Ok(d) => d,
            Err(e) => return json!({"on": false, "error": e.to_string()}),
        };
        if !models::downloaded(asr::TAG, &d) {
            return json!({"on": false, "need": format!("row-{}", asr::TAG), "error": format!("Модель {} необходимо скачать", models::gigaam().title)});
        }
        self.state().on = true;
        self.load(&d);
        if self.rec.recording() {
            let trouble = self.ready();
            if !trouble.is_empty() {
                self.state().on = false;
                return json!({"on": false, "error": trouble});
            }
            self.live_begin();
        }
        json!({"on": true})
    }

    /// Загрузить модель в фоне, один раз.
    fn load(self: &Arc<Self>, d: &Path) {
        let mut s = self.state();
        if s.engine.is_some() || s.loading {
            return;
        }
        (s.loading, s.error) = (true, String::new());
        let (me, d) = (self.clone(), d.to_path_buf());
        std::thread::spawn(move || {
            let threads = cpu::threads();
            if !me.worker.busy() {
                cpu::pin(threads);
            }
            // всегда на процессоре: на коротких фразах он быстрее встроенной видеокарты (замер – в live.py)
            let load = || -> Result<Engine> {
                let voices = if models::downloaded(models::ROLES, &d) { speakers::extractor(&d, 2).ok() } else { None };
                Ok(Engine { asr: asr::Recognizer::load(&models::gigaam().file(&d), "cpu", threads as i32)?, voices, vad: d.join("vad").join("silero_vad.onnx") })
            };
            let got = std::panic::catch_unwind(std::panic::AssertUnwindSafe(load)).unwrap_or_else(|_| Err(anyhow::anyhow!("ошибка в программе")));
            let mut s = me.state();
            s.loading = false;
            let event = match got {
                Ok(e) => {
                    (s.by_voice, s.engine) = (e.voices.is_some(), Some(Arc::new(Mutex::new(e))));
                    json!({"type": "live_loaded"})
                }
                Err(e) => {
                    s.error = format!("Модель для текста на ходу не загрузилась: {e:#}");
                    json!({"type": "live", "kind": "error", "text": s.error})
                }
            };
            drop(s);
            me.loaded.notify_all();
            (me.emit)(event);
        });
    }

    /// Дождаться модели; не загрузилась раньше – ещё одна попытка. -> почему её нет.
    fn ready(self: &Arc<Self>) -> String {
        match places::models() {
            Ok(d) => self.load(&d),
            Err(e) => return e.to_string(),
        }
        let s = self.loaded.wait_timeout_while(self.state(), Duration::from_secs(120), |s| s.loading).unwrap_or_else(|e| e.into_inner()).0;
        if s.engine.is_some() {
            String::new()
        } else if s.error.is_empty() {
            "Модель для текста на ходу не успела загрузиться".into()
        } else {
            s.error.clone()
        }
    }

    /// Новый сеанс – когда прежний закрылся: его фразы войдут в черновик этой записи.
    fn live_begin(self: &Arc<Self>) {
        let _one = self.closing.lock().unwrap_or_else(|e| e.into_inner());
        self.live_start();
    }

    fn live_start(self: &Arc<Self>) {
        let mut s = self.state();
        let Some(engine) = s.engine.clone().filter(|_| s.live.is_none() && self.rec.recording()) else { return };
        let me = self.clone();
        let emit: Emit = Arc::new(move |e: Value| {
            let broken = e["kind"] == "error";
            (me.emit)(e);
            if broken { // сеанс сломался или не успевает: отцепить, очередь продолжить
                me.state().on = false;
                let me = me.clone();
                std::thread::spawn(move || me.live_stop());
            }
        });
        let name = places::me();
        let live = Live::start(Setup {
            engine, emit, recording: s.recording.clone(), me: if name.is_empty() { "Я".into() } else { name },
            call: self.rec.state()["missing"].as_object().is_some_and(|m| m.is_empty()), // открылись оба источника
            prior: s.prior.clone(),
            voices: s.by_voice.then(|| self.voices(&mut s)),
        });
        let feed = live.feed.clone();
        self.rec.set_tap(Some(Arc::new(move |src, block, pos| feed.put(src, block, pos))));
        s.live = Some(live);
        self.worker.hold(true); // под замком: «Стоп» закроет сеанс только вместе с паузой очереди
        drop(s);
        if self.worker.busy() {
            (self.emit)(json!({"type": "queue", "message": HOLD}));
        }
    }

    fn live_stop(self: &Arc<Self>) {
        let _one = self.closing.lock().unwrap_or_else(|e| e.into_inner());
        self.rec.set_tap(None);
        let live = self.state().live.take();
        if let Some(live) = live {
            let draft = live.close();
            self.state().prior = draft;
        }
        if self.state().on && self.rec.recording() { // включили снова, пока закрывался сломавшийся
            self.live_start();
        } else if self.worker.held() {
            self.worker.hold(false);
            if self.worker.busy() {
                (self.emit)(json!({"type": "queue", "message": ""}));
            }
        }
    }

    // ---------------------------------------------------------------- участники записи

    fn voices(&self, s: &mut State) -> Arc<Voices> {
        s.voices.get_or_insert_with(|| Arc::new(Voices::new(people::load(&places::voices()), &places::me(), self.queue.opts().voice_sim))).clone()
    }

    fn tell_voices(&self) {
        let v = self.state().voices.clone();
        if let Some(v) = v {
            (self.emit)(session::voices_event(&v));
        }
    }

    pub fn panel(&self) -> Value {
        let mut s = self.state();
        let v = self.voices(&mut s);
        with(v.panel(), "voices", json!(s.by_voice || s.engine.is_none()))
    }

    /// Правка участников; имя с ошибкой не меняет ничего.
    fn change(&self, name: &str, change: impl FnOnce(&Voices)) -> Value {
        let bad = if name.is_empty() { String::new() } else { people::name_error(name) };
        if !bad.is_empty() {
            return with(self.panel(), "error", json!(bad));
        }
        let v = self.voices(&mut self.state());
        change(&v);
        self.tell_voices();
        self.panel()
    }

    pub fn add(&self, name: &str) -> Value {
        if name.is_empty() { self.panel() } else { self.change(name, |v| v.add(name)) }
    }

    pub fn rename(&self, id: usize, name: &str) -> Value {
        self.change(name, |v| v.rename(id, name))
    }

    pub fn merge(&self, src: usize, dst: usize) -> Value {
        self.change("", |v| v.merge(src, dst))
    }

    pub fn remove(&self, id: usize) -> Value {
        self.change("", |v| v.remove(id))
    }
}
