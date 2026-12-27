//! Диктофон окна: запись, текст на ходу, панель участников и передача готовой записи в очередь. Пока идёт
//! текст на ходу, очередь держится на паузе: её распознавание отняло бы процессор.
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::Duration;

use anyhow::{Context, Result};
use serde_json::{json, Value};

use crate::queue::{Emit, Queue, Worker};
use crate::recorder::{self, Recorder};
use crate::session::{self, Draft, Listen, Live, Setup};
use crate::tools::Tools;
use crate::voices::Voices;
use crate::{asr, cpu, models, people, places};

pub const HOLD: &str = "Очередь на паузе, пока идёт текст на ходу";

#[derive(Default)]
struct State {
    on: bool, // переключатель «Текст на ходу»
    engine: Option<Arc<dyn Listen>>,
    by_voice: bool, // модели разметки скачаны: подписи по голосу
    roles: bool, // модели разметки были, когда загружали: второй раз ради них не загружать, даже если они не заработали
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
    tools: Arc<dyn Tools>,
    start_queue: Box<dyn Fn() -> String + Send + Sync>, // «Начать» окна: скажет, если модель не скачана
    rec: Recorder,
    state: Mutex<State>,
    loaded: Condvar,
    finishing: Mutex<()>, // запись заканчивают по одному: закрытие окна дождётся «Стоп», который уже сводит дорожки
    leaving: AtomicBool,  // окно закрывается: очередь не запускать
    closing: Mutex<()>, // сеанс закрывается по одному: «Стоп» дождётся того, кто уже закрывает
}

fn with(mut a: Value, k: &str, v: Value) -> Value {
    a[k] = v;
    a
}

impl Dictaphone {
    pub fn new(queue: Arc<Queue>, worker: Arc<Worker>, emit: Emit, tools: Arc<dyn Tools>, start_queue: Box<dyn Fn() -> String + Send + Sync>) -> Arc<Self> {
        Arc::new(Self { queue, worker, emit, rec: Recorder::new(tools.clone()), tools, start_queue, state: Default::default(), loaded: Default::default(),
                        finishing: Default::default(), leaving: Default::default(), closing: Default::default() })
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    // ---------------------------------------------------------------- запись

    pub fn info(&self) -> Value {
        let mut v = with(self.rec.state(), "live", json!(self.state().on));
        for (src, name) in recorder::SOURCES { // available: "" или почему записать нельзя
            let found = self.tools.devices(src);
            v["available"][name] = json!(found.as_ref().map_or_else(|e| format!("{e:#}"), |_| String::new()));
            let d = found.unwrap_or_default();
            v["devices"][name] = json!({"list": d.list.iter().map(|x| json!({"id": x.id, "name": x.name})).collect::<Vec<_>>(), "usual": d.usual,
                                        "chosen": places::device(name).map(|(id, name)| json!({"id": id, "name": name}))});
        }
        v
    }

    /// Писать с другого устройства, можно и посреди записи; пусто – как в Windows. Не открылось – остаётся прежнее.
    pub fn device(&self, source: &str, id: &str) -> Value {
        let set = || -> Result<()> {
            let Some(&(src, name)) = recorder::SOURCES.iter().find(|s| s.1 == source) else { anyhow::bail!("нет источника {source}") };
            let found = if id.is_empty() { None } else {
                Some(self.tools.devices(src)?.list.into_iter().find(|d| d.id == id).context("Устройство не подключено")?)
            };
            let was = places::device(name);
            places::set_device(name, found.as_ref().map(|d| (&*d.id, &*d.name)))?; // не сохранилось – и запись не трогать
            if let Err(e) = self.rec.switch(src, found, true) {
                places::set_device(name, was.as_ref().map(|(id, name)| (&**id, &**name))).ok();
                return Err(e);
            }
            Ok(())
        };
        match set() {
            Ok(()) => self.info(),
            Err(e) => json!({"error": format!("{e:#}")}),
        }
    }

    /// Источника в начале записи не было, а теперь подключили: писать и его.
    pub fn join(self: &Arc<Self>, source: &str) -> Value {
        if let Some(&(src, name)) = recorder::SOURCES.iter().find(|s| s.1 == source) {
            match self.rec.switch(src, recorder::picked(name), false) {
                Ok(true) if self.state().live.is_some() => { // теперь микрофон – пользователь: сеанс заново, написанное остаётся
                    let me = self.clone();
                    places::spawn(move || me.live_stop());
                }
                Ok(_) => {}
                Err(e) => crate::journal::write(&format!("ОШИБКА, {name} не подключился к записи: {e:#}")),
            }
        }
        self.info()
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
                if let Some(v) = &s.voices { // панель открыли до записи
                    v.refresh(people::load(&places::voices()), &places::me());
                }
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
        let (path, id) = match self.finish(Some(speakers)) {
            Ok(done) => done,
            Err(e) => return json!({"error": format!("{e:#}")}),
        };
        let start = !id.is_empty() && !self.worker.busy() && !self.leaving.load(Ordering::Relaxed);
        let message = if start { (self.start_queue)() } else { String::new() };
        (self.emit)(json!({"type": "queue", "message": ""}));
        json!({"path": path, "id": id, "message": message})
    }

    /// Окно закрывается: запись сводится и встаёт в очередь – распознается, когда программу откроют снова. «Стоп», нажатый
    /// перед самым закрытием, доделывает своё.
    pub fn close(self: &Arc<Self>) {
        self.leaving.store(true, Ordering::Relaxed);
        if self.rec.recording() {
            if let Err(e) = self.finish(None) { // не свелось – дорожки остаются
                crate::journal::write(&format!("ОШИБКА, запись при закрытии: {e:#}"));
            }
        }
        let _wait = self.finishing.lock().unwrap_or_else(|e| e.into_inner());
        self.live_stop();
    }

    /// Закончить запись: свести дорожки, дописать текст на ходу, поставить в очередь первой. -> (файл, id в очереди).
    fn finish(self: &Arc<Self>, speakers: Option<bool>) -> Result<(PathBuf, String)> {
        let _one = self.finishing.lock().unwrap_or_else(|e| e.into_inner());
        let saved = self.rec.stop();
        self.live_stop();
        let (voices, draft) = {
            let mut s = self.state();
            (s.voices.take(), std::mem::take(&mut s.prior)) // следующая запись – со своими участниками
        };
        let (path, sec) = saved?;
        session::stamp(&path);
        let added = self.queue.add(std::slice::from_ref(&path), true, speakers).items;
        let id = added.first().map_or(String::new(), |i| i.id.clone());
        if let Some((spoke, names)) = voices.and_then(|v| v.wanted()) {
            self.queue.edit(&id, |i| {
                if spoke > 1 && draft.whole(sec) { // участников поправили руками, и текст на ходу слышал всех: их число
                    i.clusters = spoke;
                }
                i.expected = names; // кого не окажется в расшифровке – окно покажет «не найден»
            });
        }
        Ok((path, id))
    }

    /// Забыть модели текста на ходу: их удаляют или меняют папку. false – ими сейчас пишется текст.
    pub fn unload(&self) -> bool {
        let mut s = self.state();
        let free = s.live.is_none() && !s.loading;
        if free {
            (s.engine, s.by_voice, s.roles) = (None, false, false);
        }
        free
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
        // модели разметки скачали уже после загрузки: загрузить снова, с подписями по голосу
        let roles = models::downloaded(models::ROLES, d);
        let stale = !s.roles && s.live.is_none() && roles;
        if s.engine.is_some() && !stale || s.loading {
            return;
        }
        (s.loading, s.roles, s.error) = (true, roles, String::new());
        let (me, d) = (self.clone(), d.to_path_buf());
        places::spawn(move || {
            let threads = cpu::threads();
            if !me.worker.busy() {
                cpu::pin(threads);
            }
            let load = || me.tools.listener(&d, threads);
            let got = std::panic::catch_unwind(std::panic::AssertUnwindSafe(load)).unwrap_or_else(|_| Err(anyhow::anyhow!("ошибка в программе")));
            let mut s = me.state();
            s.loading = false;
            let event = match got {
                Ok(e) => {
                    (s.by_voice, s.engine) = (e.by_voice(), Some(e));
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
                places::spawn(move || me.live_stop());
            }
        });
        let name = places::me();
        let live = engine.start(Setup {
            emit, recording: s.recording.clone(), me: if name.is_empty() { places::word("Я", "Me").into() } else { name },
            call: self.rec.both(),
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
