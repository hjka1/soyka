//! Всё, что страница окна может попросить: имя метода и его аргументы -> ответ. Само окно – в window/.
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Condvar, Mutex, TryLockError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Value};

use crate::audio::Cancelled;
use crate::dictaphone::{Dictaphone, HOLD};
use crate::models::Store;
use crate::player::Player;
use crate::tools::{Real, Tools};
use crate::queue::{Added, Emit, Item, Queue, Worker};
use crate::results::{self, Res, AUTO, DRAFT, REVIEW, SPEAKERS, TEXT};
use crate::update::Updates;
use crate::{apply, asr, cpu, estimate, journal, models, people, places, rename, transcript};

const CLOSE_WAIT: u64 = 20; // секунд ждать при закрытии, пока остановленная запись сохранит место
const APPLY_WAIT: Duration = Duration::from_secs(30); // и пока применяются правки: сами они уже сохранены
const PAGE_WAIT: Duration = Duration::from_secs(2); // пока страница дописывает правки; зависшую не ждать дольше
const VOICES_BUSY: &str = "Чтобы изменить имя, остановите очередь и примените правки";
const QUEUE_BUSY: &str = "Чтобы изменить настройки, остановите очередь";

/// Что умеет только само окно: выбор файлов и закрыться.
pub trait Dialogs: Send + Sync {
    fn files(&self) -> Vec<PathBuf>;
    fn folder(&self, from: &Path) -> Option<PathBuf>;
    /// Как крестиком: с сохранением всего начатого.
    fn close(&self);
}

pub struct Api {
    queue: Arc<Queue>,
    worker: Arc<Worker>,
    models: Arc<Store>,
    updates: Arc<Updates>,
    dictaphone: Arc<Dictaphone>,
    player: Player,
    emit: Emit,
    tools: Arc<dyn Tools>,
    dialogs: Box<dyn Dialogs>,
    removed: Mutex<HashMap<String, (Item, usize)>>, // убранные из списка: чтобы вернуть
    reviews: Mutex<HashMap<String, Arc<Review>>>,   // открытые вкладки «Правки» по ключу
    applying: Mutex<Vec<(String, JoinHandle<()>)>>, // «Применить» (id записи): закрытие окна не должно оборвать запись голосов
    left: (Mutex<bool>, Condvar),                   // страница дописала правки: окно можно закрывать
}

/// Вкладка «Правки» одной расшифровки: той модели, с которой её открыли. Файлы ищутся по записи каждый раз: её могли переименовать.
struct Review {
    id: String,
    tag: String,
    sig: Mutex<String>, // отпечаток слов открытой расшифровки: черновик и сохранение – только к ней
}

impl Review {
    fn new(id: &str, tag: &str) -> Arc<Self> {
        Arc::new(Self { id: id.into(), tag: tag.into(), sig: Default::default() })
    }

    fn key(&self) -> String {
        format!("{}:{}", self.id, self.tag)
    }
}

/// Аргументы вызова из страницы: чего нет – пусто.
struct Args(Vec<Value>);

impl Args {
    fn str(&self, i: usize) -> &str {
        self.0.get(i).and_then(Value::as_str).unwrap_or("")
    }
    fn on(&self, i: usize) -> bool {
        self.0.get(i).and_then(Value::as_bool).unwrap_or(false)
    }
    fn int(&self, i: usize) -> Result<i64> {
        self.0.get(i).and_then(|v| v.as_i64().or(v.as_f64().map(|f| f as i64))).context("нужно число")
    }
    fn any(&self, i: usize) -> &Value {
        self.0.get(i).unwrap_or(&Value::Null)
    }
}

fn some_names(names: &[String]) -> String {
    let more = names.len().saturating_sub(3);
    names.iter().take(3).cloned().collect::<Vec<_>>().join(", ") + &if more > 0 { format!(" и ещё {more}") } else { String::new() }
}

/// Что сказать после добавления. Всё добавилось – ничего; иначе – что добавлено и что нет.
fn added_message(r: &Added) -> String {
    let added: Vec<String> = r.items.iter().map(|i| results::name(&i.path)).collect();
    let (dup, bad, gone) = (&r.duplicates, &r.unsupported, &r.missing);
    let mut parts = vec![];
    if !dup.is_empty() && added.is_empty() {
        parts.push(if dup.len() == 1 { "Файл уже добавлен в очередь" } else { "Файлы уже добавлены в очередь" }.to_string());
    } else if !dup.is_empty() {
        parts.push(format!("Добавлены: {}. Уже в очереди: {}", some_names(&added), some_names(dup)));
    }
    if dup.is_empty() && !added.is_empty() && !(bad.is_empty() && gone.is_empty()) {
        parts.push(format!("Добавлены: {}", some_names(&added)));
    }
    if !bad.is_empty() {
        let many = bad.len() + added.len() + dup.len() > 1;
        parts.push(if many { format!("Неподдерживаемый формат: {}", some_names(bad)) } else { "Неподдерживаемый формат".into() });
    }
    if !gone.is_empty() {
        parts.push(format!("{}: {}", if gone.len() == 1 { "Не найден" } else { "Не найдены" }, some_names(gone)));
    }
    if !r.failed.is_empty() { // не скопировалась в свою папку: места нет, нет прав
        parts.push(format!("Не удалось скопировать файлы в папку записей: {}", r.failed.join(", ")));
    }
    if parts.is_empty() && added.is_empty() { "Записей не найдено".into() } else { parts.join(". ") }
}

/// Текст ошибки; занятый файл (Word держит «– speakers.txt») – понятными словами.
fn why(e: &anyhow::Error) -> String {
    let busy = e.chain().filter_map(|c| c.downcast_ref::<std::io::Error>()).any(results::is_busy);
    if busy { format!("{e}. Закройте его и нажмите «Применить» ещё раз") } else { format!("{e:#}") }
}

fn error(text: impl Into<String>) -> Value {
    json!({"error": text.into()})
}

/// Показать в Проводнике: папку или файл в ней.
fn explore(p: &Path, select: bool) -> String {
    let mut c = Command::new("explorer");
    if select {
        c.arg("/select,");
    }
    c.arg(p).spawn().map_or_else(|e| format!("Не удалось открыть: {e}"), |_| String::new())
}

impl Api {
    pub fn new(emit: Emit, dialogs: Box<dyn Dialogs>) -> Result<Arc<Self>> {
        Self::with(emit, dialogs, Arc::new(Real))
    }

    pub fn with(emit: Emit, dialogs: Box<dyn Dialogs>, tools: Arc<dyn Tools>) -> Result<Arc<Self>> {
        let new = !places::queue().exists();
        let queue = Arc::new(Queue::with(tools.clone()));
        if new { // новая очередь начинает с модели по умолчанию
            queue.change(|l| l.opts.choose(default_model()));
        }
        let names = queue.clone();
        let emit = journal::watch(emit, move |id| names.get(id).map_or(String::new(), |i| results::name(&i.path)));
        let worker = Worker::new(queue.clone(), emit.clone());
        let models = Store::new(worker.clone(), emit.clone(), tools.clone());
        let (find, start) = (queue.clone(), models.clone());
        Ok(Arc::new(Self {
            dictaphone: Dictaphone::new(queue.clone(), worker.clone(), emit.clone(), tools.clone(), Box::new(move || start.start())),
            models,
            updates: Updates::new(tools.clone(), emit.clone()),
            player: Player::new(Arc::new(move |id| Some(find.get(id)?.path)))?,
            queue, worker, emit, tools, dialogs, removed: Default::default(), reviews: Default::default(), applying: Default::default(), left: Default::default(),
        }))
    }

    /// Вызов из страницы. Ошибка – только неизвестный метод или негодные аргументы: остальное сказано в ответе.
    pub fn call(self: &Arc<Self>, name: &str, args: Vec<Value>) -> Result<Value> {
        let r = self.answer(name, args);
        match &r {
            Err(e) => journal::write(&format!("ОШИБКА, {name}: {e:#}")),
            Ok(v) => if let Some(e) = v["error"].as_str().filter(|e| !e.is_empty()) {
                journal::write(&format!("Отказ, {name}: {e}"));
            },
        }
        r
    }

    fn answer(self: &Arc<Self>, name: &str, args: Vec<Value>) -> Result<Value> {
        let a = Args(args);
        let id = a.str(0);
        Ok(match name {
            "info" => {
                let info = models::info();
                let here = |key: &str| info["models"][0]["devices"].as_array().is_some_and(|l| l.iter().any(|d| d["key"] == key));
                if !self.worker.busy() && !here(&self.queue.opts().device) { // видеокарту вынули: выбрать её снова не из чего
                    self.queue.change(|l| l.opts.device = "cpu".into());
                }
                info
            }
            "snapshot" => self.snapshot(),
            "people" => people::rows(&places::me()),
            "me" => match places::settings() {
                Ok(s) => json!({"name": s.get("me").cloned().unwrap_or(json!("")), "asked": s.contains_key("me")}),
                Err(_) => json!({"name": "", "asked": true}), // испорченные настройки скажет окно; с вопросом не приставать
            },
            "set_me" => self.set_me(a.str(0).trim(), a.on(1))?,
            "person_usage" => json!({"files": self.transcripts_with(a.str(0)).len()}),
            "rename_person" => self.rename_person(a.str(0), a.str(1).trim(), a.on(2), a.on(3))?,
            "delete_voice" => {
                let Some(_free) = self.voices_free() else { return Ok(error("Чтобы удалить голос, остановите очередь и примените правки")) };
                let deleted = people::delete(id);
                if !deleted && people::has(id) {
                    return Ok(error("Голос не удалился: файл занят другой программой"));
                }
                if deleted && id != places::me() {
                    self.queue.rename_person(id, None);
                }
                people::rows(&places::me())
            }

            "settings" => settings(),
            "set_look" => set_look(a.any(0))?,
            "choose_model" => json!(match models::get(id) {
                _ if self.worker.busy() => QUEUE_BUSY,
                None => "Нет такой модели",
                Some(m) => {
                    self.queue.change(|l| l.opts.choose(m));
                    ""
                }
            }),
            "set_default_model" => {
                if models::get(id).is_none() {
                    return Ok(error("Нет такой модели"));
                }
                places::save_settings(json!({"default_model": id}))?;
                let message = if self.use_default_model() { "" } else { "Для очереди модель выбирается справа: сейчас её менять нельзя" };
                with(settings(), json!({"message": message}))
            }
            "choose_dir" => self.choose_dir(id)?,

            "pick_files" => {
                let files = self.dialogs.files();
                if files.is_empty() { json!({"added": 0, "message": ""}) } else { self.add_paths(&files) }
            }
            "remove" => {
                if self.worker.running().as_deref() != Some(id) {
                    if let Some(gone) = self.queue.remove(id) {
                        self.removed.lock().unwrap().insert(id.into(), gone);
                    }
                }
                Value::Null
            }
            "restore" => {
                let gone = self.removed.lock().unwrap().remove(id);
                json!(if gone.is_some_and(|(item, at)| self.queue.restore(item, at)) { "" } else { "Запись уже в очереди" })
            }
            "move" => {
                self.queue.move_to(id, a.int(1)?.max(0) as usize);
                Value::Null
            }
            "set_clusters" => { let n = a.int(1)?; json!(self.worker.change_people(id, || self.queue.set_clusters(id, n))) }
            "add_person" => json!(self.worker.change_people(id, || self.queue.add_person(id, a.str(1)))),
            "remove_person" => json!(self.worker.change_people(id, || {
                self.queue.edit(id, |i| i.people.retain(|p| p != a.str(1)));
                String::new()
            })),
            "set_options" => {
                if self.worker.busy() {
                    return Ok(json!(QUEUE_BUSY));
                }
                self.queue.set_options(a.any(0));
                json!("")
            }
            "rename" => {
                if self.reviews.lock().unwrap().values().any(|r| r.id == id) { // в правках – прежние имена файлов
                    return Ok(json!({"error": "Закройте правки этой записи, потом переименуйте", "busy": false}));
                }
                if self.applies(id) {
                    return Ok(json!({"error": "Правки этой записи ещё применяются: переименуйте чуть позже", "busy": true}));
                }
                self.worker.rename(id, a.str(1)).unwrap_or_else(|e: rename::RenameError| json!({"error": e.text, "busy": e.busy}))
            }
            "cancel_rename" => done(self.worker.cancel_rename(id)),
            "restart" => done(self.worker.restart(id)),
            "retry" => done(self.worker.retry(id)),

            "start" => {
                let msg = if a.on(0) { self.models.start_or_fetch() } else { self.models.start() };
                if msg.is_empty() && self.worker.held() {
                    self.say(HOLD);
                }
                json!(msg)
            }
            "pause" => done(self.worker.pause()),
            "resume" => {
                self.worker.resume();
                json!(if self.worker.held() && self.worker.busy() { format!("{HOLD}: продолжится сама") } else { String::new() })
            }
            "stop_now" => done(if self.models.auto() { self.models.cancel_auto() } else { self.worker.stop_now() }),
            "stop_after" => done(self.worker.set_stop_after(a.on(0))),

            "play_source" => self.player.source(id, a.on(1)),
            "wave" => json!(self.wave(id)),
            "result_lines" => self.result_lines(id),
            "delete_result" => json!(self.delete_result(id, a.str(1))),
            "totals" => estimate::by_day(),
            "open_folder" => json!(self.open_folder(id, a.str(1))),
            "result_text" => self.result_text(id, a.str(1)),
            "set_copy" => json!(set_copy(a.any(0))?),
            "open_log" => json!(if journal::file().exists() { explore(&journal::file(), true) } else { "Журнал пока пуст".into() }),
            "page_error" => done(journal::write(&format!("ОШИБКА в окне: {id}"))),
            "leave" => {
                *self.left.0.lock().unwrap() = true;
                done(self.left.1.notify_all())
            }
            "open_dir" => {
                let d = if id == "models" { places::models() } else { places::recordings() };
                json!(match d.and_then(|d| { std::fs::create_dir_all(&d)?; Ok(d) }) { Ok(d) => explore(&d, false), Err(e) => format!("{e:#}") })
            }
            "reveal" => json!(if Path::new(id).exists() { explore(Path::new(id), true) } else { "Файла уже нет".into() }),

            "review_open" => self.review_open(id, a.str(1)),
            "review_close" => {
                let mut open = self.reviews.lock().unwrap();
                if a.any(0).is_null() { open.clear() } else { open.remove(id); } // без ключа – все: окно перезагрузилось
                Value::Null
            }
            "review_draft" => json!(match self.review(id) {
                Some(r) => self.draft(&r, a.any(1).as_str()).map_or_else(|e| format!("Черновик правок не сохранился: {e:#}"), |_| String::new()),
                None => String::new(),
            }),
            "review_save" => match self.review(id) {
                Some(r) => applied(self.review_save(r, a.str(1))),
                None => json!({"ok": false, "text": "Правки закрыты"}),
            },
            "review_namesakes" => {
                let (item, tag) = id.split_once(':').context("нет такой вкладки")?; // вопрос мог прийти уже после её закрытия
                applied(self.namesakes(self.review(id).unwrap_or_else(|| Review::new(item, tag)), a.any(1)))
            }

            "models" => self.models.rows(),
            "download_model" => json!(self.models.download(id)),
            "cancel_download" => done(self.models.cancel(id)),
            "delete_model" => {
                if [asr::TAG, models::ROLES].contains(&id) && !self.dictaphone.unload() { // текст на ходу держит эти файлы
                    return Ok(error("Модель занята текстом на ходу: удалите её, когда он закончится"));
                }
                self.models.delete(id)
            }

            "updates" => self.updates.now(),
            "update_check" => done(self.updates.look(false)),
            "update_auto" => done(self.updates.set_auto(a.on(0))?),
            "update_get" => done(self.updates.download()),
            "update_cancel" => done(self.updates.cancel()),
            "update_install" => json!(self.install_update()),
            "update_news" => json!(explore(Path::new(&self.updates.news()), false)),

            "rec_info" => self.dictaphone.info(),
            "rec_state" => self.dictaphone.now(),
            "rec_source" => self.dictaphone.source(a.str(0), a.on(1)),
            "rec_device" => self.dictaphone.device(a.str(0), a.str(1)),
            "rec_join" => self.dictaphone.join(id),
            "rec_start" => self.dictaphone.start(),
            "rec_stop" => self.dictaphone.stop(a.on(0)),
            "live_set" => self.dictaphone.live_set(a.on(0)),
            "live_people" => self.dictaphone.panel(),
            "live_add" => self.dictaphone.add(a.str(0).trim()),
            "live_rename" => self.dictaphone.rename(a.int(0)? as usize, a.str(1).trim()),
            "live_merge" => self.dictaphone.merge(a.int(0)? as usize, a.int(1)? as usize),
            "live_remove" => self.dictaphone.remove(a.int(0)? as usize),
            _ => bail!("нет метода {name}"),
        })
    }

    fn say(&self, message: &str) {
        (self.emit)(json!({"type": "queue", "message": message}));
    }

    /// Модель по умолчанию – очереди, если она стоит и ни одна запись не ждёт продолжения (её продолжают той же моделью).
    fn use_default_model(&self) -> bool {
        let waits = |s: Value| s["items"].as_array().is_some_and(|l| l.iter().any(|i| i["state"] == "paused"));
        if self.worker.busy() || waits(self.worker.snapshot()) {
            return false;
        }
        self.queue.change(|l| l.opts.choose(default_model()));
        true
    }

    /// Закрыть окно и поставить скачанное обновление; иначе – почему нельзя.
    fn install_update(&self) -> String {
        if self.worker.busy() || self.models.working() || self.dictaphone.now()["recording"] == true {
            return "Чтобы обновить программу, остановите очередь, запись и загрузку моделей".into();
        }
        let refused = self.updates.arm();
        if refused.is_empty() {
            self.dialogs.close();
        }
        refused
    }

    /// Следить за новыми версиями: только в самой программе, не в тестах.
    pub fn watch_updates(&self) {
        self.updates.start();
    }

    /// Установщик обновления, который надо запустить после закрытия.
    pub fn update_to_run(&self) -> Option<PathBuf> {
        self.updates.armed()
    }

    /// Перед закрытием: страница дописывает правки, набранные только что, и отвечает «leave».
    pub fn ask_page(&self) {
        (self.emit)(json!({"type": "leave"}));
        let (left, told) = &self.left;
        if !*told.wait_timeout_while(left.lock().unwrap(), PAGE_WAIT, |left| !*left).unwrap().0 {
            journal::write("Окно не ответило перед закрытием: последняя правка могла не сохраниться");
        }
    }

    /// Окно закрывается: место записи в работе сохраняется, правки дописываются.
    pub fn close(&self) {
        self.dictaphone.close();
        if self.worker.busy() {
            self.worker.resume();
            self.worker.hold(false);
            self.worker.stop_now();
            self.worker.wait(CLOSE_WAIT);
        }
        let (applying, t) = (std::mem::take(&mut *self.applying.lock().unwrap()), Instant::now());
        while applying.iter().any(|a| !a.1.is_finished()) {
            if t.elapsed() > APPLY_WAIT {
                journal::write("Закрыта, не дождавшись, пока применятся правки: «– speakers.txt» и голоса могли остаться прежними");
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        self.player.close();
        self.worker.wave.close();
    }

    fn snapshot(&self) -> Value {
        let (s, key) = (self.worker.snapshot(), self.queue.opts().tag());
        // настройки испорчены: где модели, неизвестно – не звать скачивать, а сказать почему
        let (need, trouble) = match places::models() {
            Ok(d) => (models::missing(&key, s["needs_speakers"] == true, &d), self.queue.trouble().to_string()),
            Err(e) => (vec![], e.to_string()),
        };
        with(s, json!({"model_key": key, "missing": need, "downloads": self.models.downloads(), "settings_error": trouble}))
    }

    /// Рисунок громкости для плеера: посчитан при распознавании или сейчас; пусто – записи нет или звук не читается.
    fn wave(&self, id: &str) -> String {
        loop {
            let one = self.worker.wave.count(); // включают запись за записью – ffmpeg работает один
            match self.wave_now(id) {
                Err(e) if e.is::<Cancelled>() => { // запись переименовывают: потом – сначала
                    drop(one);
                    std::thread::sleep(Duration::from_millis(20));
                }
                r => return r.unwrap_or_default(),
            }
        }
    }

    fn wave_now(&self, id: &str) -> Result<String> {
        let Some(item) = self.queue.get(id) else { return Ok(String::new()) };
        let file = results::recording_file(&item.path, results::WAVE);
        let when = |p: &Path| p.metadata().and_then(|m| m.modified()).ok();
        if when(&file) >= when(&item.path) { // запись не подменили другой
            if let Some(w) = results::read_text(&file).ok().filter(|w| !w.is_empty() && w.bytes().all(|b| b.is_ascii_alphanumeric())) {
                return Ok(w);
            }
        }
        let made = self.tools.wave(&item.path, &|| self.worker.wave.unwanted())?;
        let now = self.queue.get(id).map(|i| i.path).filter(|p| p.exists()); // пока считалось, запись могли переименовать или убрать
        if let Some(p) = now {
            results::write(&results::recording_file(&p, results::WAVE), &made).ok(); // папка только для чтения – посчитается и в следующий раз
        }
        Ok(made)
    }

    /// Записи и папки с ними: из окна выбора или перетащенные.
    pub fn add_paths(&self, paths: &[PathBuf]) -> Value {
        let r = self.queue.add(paths, false, None);
        let message = added_message(&r);
        self.say(&message);
        json!({"added": r.items.len(), "message": message})
    }

    /// Перетащили в окно; у вложения из письма и картинки из браузера файла на диске нет.
    pub fn dropped(&self, paths: &[PathBuf]) {
        if paths.is_empty() {
            self.say("Файл необходимо добавить из папки");
        } else {
            self.add_paths(paths);
        }
    }

    // ---------------------------------------------------------------- люди

    /// Имя «Я». Пустое – «Пропустить» при первом запуске. Под этим именем уже есть голос, а своего нет – сначала спросить:
    /// это может быть сам пользователь из прошлых правок, а может – другой человек.
    fn set_me(&self, name: &str, sure: bool) -> Result<Value> {
        let old = places::me();
        if name.is_empty() {
            if !old.is_empty() {
                return Ok(error("Имя не может быть пустым"));
            }
            places::save_settings(json!({"me": ""}))?;
            return Ok(json!({"people": people::rows("")}));
        }
        let bad = people::name_error(name);
        if !bad.is_empty() {
            return Ok(error(bad));
        }
        let mine = !old.is_empty() && people::has(&old);
        if people::has(name) && !people::same_name(name, &old) && !mine && !sure {
            return Ok(json!({"confirm": format!("Голос «{name}» уже сохранён. Это ваш голос?")}));
        }
        if !old.is_empty() && old != name {
            let Some(_free) = self.voices_free() else { return Ok(error(VOICES_BUSY)) };
            match people::rename(&old, name) {
                Err(None) => return Ok(error(format!("Голос «{name}» уже сохранён: удалите его в «Людях» или выберите другое имя"))),
                Err(Some(e)) => return Ok(error(format!("Не удалось переименовать: {e}"))),
                Ok(()) => self.queue.rename_person(&old, Some(name)),
            }
        }
        places::save_settings(json!({"me": name}))?;
        (self.emit)(json!({"type": "people"}));
        Ok(json!({"people": people::rows(name)}))
    }

    /// Голоса не заняты: их читает распознавание и пишут правки. None – заняты.
    fn voices_free(&self) -> Option<std::sync::MutexGuard<'_, ()>> {
        match self.worker.files.try_lock() {
            Ok(g) => Some(g),
            Err(TryLockError::Poisoned(e)) => Some(e.into_inner()),
            Err(TryLockError::WouldBlock) => None,
        }
    }

    fn transcripts_with(&self, name: &str) -> Vec<Res> {
        let mut dirs: Vec<PathBuf> = self.queue.lock().items.iter().filter_map(|i| Some(i.path.parent()?.to_path_buf())).collect();
        dirs.sort();
        dirs.dedup();
        transcript::with_person(name, &dirs, places::recordings().ok())
    }

    /// Человек из «Людей»: голос, записи очереди, у «Я» – имя в настройках; files – и в готовых расшифровках.
    /// Под новым именем уже другой человек – отказ. «Я» без своего голоса может взять сохранённый (sure).
    fn rename_person(&self, old: &str, new: &str, files: bool, sure: bool) -> Result<Value> {
        let me = places::me();
        let is_me = !me.is_empty() && people::same_name(old, &me);
        let bad = people::name_error(new);
        if !bad.is_empty() {
            return Ok(error(bad));
        }
        if new == old {
            return Ok(json!({"people": people::rows(&me)}));
        }
        let listed = || people::rows(&me).as_array().is_some_and(|l| l.iter().any(|p| people::same_name(p["name"].as_str().unwrap_or(""), new)));
        let taken = !people::same_name(old, new) && (people::has(new) || listed());
        if taken {
            if !is_me || people::has(old) {
                return Ok(error(format!("«{new}» уже есть в «Людях»: выберите другое имя")));
            }
            if !sure {
                return Ok(json!({"confirm": format!("Голос «{new}» уже сохранён. Это ваш голос?")}));
            }
        }
        let found = if files { self.transcripts_with(old) } else { vec![] };
        for r in self.reviews.lock().unwrap().values() {
            if let Some(open) = self.result_of(r).ok().filter(|o| found.contains(o)) {
                return Ok(error(format!("Закройте правки «{}»: в них старое имя", open.stem)));
            }
        }
        let mut failed = 0;
        {
            let Some(_free) = self.voices_free() else { return Ok(error(VOICES_BUSY)) };
            if !taken {
                match people::rename(old, new) {
                    Err(None) => return Ok(error(format!("«{new}» уже есть в «Людях»: выберите другое имя"))),
                    Err(Some(e)) => return Ok(error(format!("Не удалось переименовать: {e}"))),
                    Ok(()) => {}
                }
            }
            for r in &found {
                failed += transcript::rename_person(r, old, new).is_err() as usize;
            }
        }
        self.queue.rename_person(old, Some(new));
        if is_me {
            places::save_settings(json!({"me": new}))?;
        }
        (self.emit)(json!({"type": "people"}));
        (self.emit)(json!({"type": "applied"})); // готовый текст – с новым именем
        let mut out = json!({"people": people::rows(&places::me()), "changed": found.len() - failed});
        if failed > 0 {
            out["error"] = json!(format!("Не удалось поменять имя в {failed} из {} расшифровок: файлы открыты или испорчены", found.len()));
        }
        Ok(out)
    }

    // ---------------------------------------------------------------- настройки

    fn choose_dir(&self, which: &str) -> Result<Value> {
        let busy = || Ok(error("Чтобы изменить папку моделей, остановите очередь и загрузку"));
        let models = which == "models";
        if models && (self.worker.busy() || self.models.working()) {
            return busy();
        }
        // испорченный settings.json: выбор папки его и починит
        let now = if models { places::models() } else { places::recordings() }.unwrap_or_default();
        if let Some(d) = self.dialogs.folder(&now) {
            if !models {
                places::save_settings(json!({"recordings_dir": d}))?;
            } else if !self.dictaphone.unload() || !self.models.set_folder(&d.to_string_lossy()) { // очередь успели запустить, пока было открыто окно
                return busy();
            }
        }
        Ok(settings())
    }

    // ---------------------------------------------------------------- готовые расшифровки

    /// Файл готового результата записи (tag пуст – той модели, что показана в списке).
    fn result(&self, id: &str, kind: &str, tag: &str) -> Option<PathBuf> {
        self.worker.result_of(id, tag).map(|r| r.path(kind)).filter(|p| p.exists())
    }

    /// Что читать: «– speakers.txt», а если запись потом распознали заново без спикеров – новый «– text.txt».
    fn readable(&self, id: &str, tag: &str) -> Option<PathBuf> {
        let when = |p: &PathBuf| p.metadata().and_then(|m| m.modified()).map_or(0.0, results::seconds);
        match (self.result(id, SPEAKERS, tag), self.result(id, TEXT, tag)) {
            (Some(s), Some(t)) => Some(if when(&t) > when(&s) + 2.0 { t } else { s }), // со спикерами «– speakers.txt» пишется последним; 2 с – файлы могли скопировать
            (s, t) => s.or(t),
        }
    }

    /// Правки этой записи ещё применяются или ждут очереди.
    fn applies(&self, id: &str) -> bool {
        self.applying.lock().unwrap().iter().any(|(rec, t)| rec == id && !t.is_finished())
    }

    fn open_folder(&self, id: &str, tag: &str) -> String {
        let Some(item) = self.queue.get(id) else { return "Записи больше нет в очереди".into() };
        let made = || self.result(id, SPEAKERS, tag).or_else(|| self.result(id, TEXT, tag));
        let p = if tag.is_empty() { item.path } else { made().unwrap_or(item.path) };
        match p.parent() {
            _ if p.exists() => explore(&p, true),
            Some(d) if d.exists() => explore(d, false),
            _ => "Папки записи нет".into(),
        }
    }

    /// Расшифровка одним текстом – скопировать; в заголовке – имя записи, без метки модели.
    fn result_text(&self, id: &str, tag: &str) -> Value {
        if self.applies(id) { // в файле пока прежний текст
            return error("Правки ещё применяются, скопируйте чуть позже");
        }
        let Some((p, item)) = self.readable(id, tag).zip(self.queue.get(id)) else {
            return error("Расшифровки нет: её удалили или запись распознаётся заново");
        };
        let res = Res::of(&item.path, tag);
        if p == res.path(SPEAKERS) && draft_of(&res, &current_sig(&res)).is_some() { // правки закрыли, оставив черновиком
            return error("Сначала примените правки: без этого скопируется прежний текст");
        }
        match results::read_text(&p) {
            Ok(t) => json!({"text": t.replacen(&format!("# {}\n", res.base()), &format!("# {}\n", res.stem), 1)}),
            Err(e) => error(format!("Текст не прочитался: {e}")),
        }
    }

    /// Готовый текст: [{start, who, text}] из «– speakers.txt» или «– text.txt».
    fn result_lines(&self, id: &str) -> Value {
        let Some(p) = self.readable(id, "") else { return json!({"lines": []}) };
        let spk = self.result(id, SPEAKERS, "").filter(|s| *s == p);
        let text = match results::read_text(&p) {
            Ok(t) => t,
            Err(e) => return json!({"lines": [], "error": format!("Текст не прочитался: {e}")}),
        };
        let line = |l: &str| -> Option<Value> { // [00:01:23] Имя: текст
            let (time, rest) = l.strip_prefix('[')?.split_once("] ")?;
            let t: Vec<u64> = time.split(':').map(|x| x.parse().ok()).collect::<Option<_>>()?;
            let [h, m, s] = t[..] else { return None };
            let (who, text) = rest.split_once(": ").filter(|_| spk.is_some()).unwrap_or(("", rest));
            Some(json!({"start": h * 3600 + m * 60 + s, "who": who, "text": text}))
        };
        json!({"lines": text.lines().filter_map(line).collect::<Vec<_>>()})
    }

    fn delete_result(&self, id: &str, tag: &str) -> String {
        if self.reviews.lock().unwrap().contains_key(&format!("{id}:{tag}")) {
            return "Закройте правки этой расшифровки".into();
        }
        let Some(_free) = self.voices_free() else { return "Чтобы удалить расшифровку, остановите очередь и примените правки".into() };
        let Some(item) = self.queue.get(id) else { return "Не удалось удалить: записи больше нет в очереди".into() };
        results::delete(&Res::of(&item.path, tag)).map_or_else(|e| format!("Не удалось удалить: {e}"), |_| String::new())
    }

    // ---------------------------------------------------------------- вкладка «Правки»

    fn review(&self, key: &str) -> Option<Arc<Review>> {
        self.reviews.lock().unwrap().get(key).cloned()
    }

    fn result_of(&self, r: &Review) -> Result<Res> {
        // убрали из списка, пока правки ждали очереди: они всё равно применятся
        let gone = || self.removed.lock().unwrap().get(&r.id).map(|(item, _)| Res::of(&item.path, &r.tag).path(AUTO)).filter(|p| p.exists());
        let auto = self.result(&r.id, AUTO, &r.tag).or_else(gone).context("записи или её расшифровки со спикерами больше нет в очереди")?;
        Ok(results::parse(&auto).context("файл расшифровки находится не в своей папке")?.0)
    }

    fn review_open(&self, id: &str, tag: &str) -> Value {
        if self.result(id, AUTO, tag).is_none() {
            return error("Править нечего: запись распознана без спикеров");
        }
        let r = Review::new(id, tag);
        let load = || -> Result<Value> {
            let res = self.result_of(&r)?;
            let data = transcript::current(&res).context("расшифровка испорчена")?;
            let sig = transcript::signature(&data);
            let draft = draft_of(&res, &sig);
            *r.sig.lock().unwrap() = sig;
            Ok(json!({"id": r.key(), "title": res.stem, "data": data, "draft": draft}))
        };
        match load() {
            Ok(v) => {
                self.reviews.lock().unwrap().insert(r.key(), r);
                v
            }
            Err(e) => error(format!("Правки не открылись: {e:#}")),
        }
    }

    /// Черновик – к той расшифровке, что открыта: её могли заменить, пока правили. None – убрать.
    fn draft(&self, r: &Review, body: Option<&str>) -> Result<()> {
        let p = self.result_of(r)?.path(DRAFT);
        match body {
            None if p.exists() => std::fs::remove_file(p)?,
            None => {}
            Some(body) => {
                let mut d: Value = serde_json::from_str(body)?;
                d["base"] = json!(*r.sig.lock().unwrap());
                results::write(&p, &places::json_line(&d))?;
            }
        }
        Ok(())
    }

    /// «Применить»: правки – в .review.json, затем пересобрать файлы и пополнить голоса.
    fn review_save(self: &Arc<Self>, r: Arc<Review>, body: &str) -> Result<()> {
        let res = self.result_of(&r)?;
        let old = r.sig.lock().unwrap().clone();
        if !old.is_empty() && current_sig(&res) != old {
            bail!(Told("Запись распознана заново: закройте правки и откройте снова".into()));
        }
        results::write(&res.path(REVIEW), &transcript::edits_body(body, &res)?)?;
        *r.sig.lock().unwrap() = current_sig(&res); // действуют уже эти правки: черновик дальше – к ним
        std::fs::remove_file(res.path(DRAFT)).ok();
        self.apply(r, vec![]);
        Ok(())
    }

    /// Ответ «Кто это?» на непохожие голоса: {имя: ""} – тот же человек, {имя: "новое"} – другой, в правках он получает новое имя.
    fn namesakes(self: &Arc<Self>, r: Arc<Review>, answers: &Value) -> Result<()> {
        let js = self.result_of(&r)?.path(REVIEW);
        let answers: Vec<(&String, &str)> = answers.as_object().into_iter().flatten().map(|(k, v)| (k, v.as_str().unwrap_or("").trim())).collect();
        for (old, new) in answers.iter().filter(|a| !a.1.is_empty()) {
            let bad = if old == new { format!("Укажите имя, отличное от «{old}»") } else { people::name_error(new) };
            if !bad.is_empty() {
                bail!(Told(bad));
            }
        }
        let others: Vec<(&str, &str)> = answers.iter().filter(|a| !a.1.is_empty()).map(|a| (a.0.as_str(), a.1)).collect();
        if !others.is_empty() {
            transcript::rename_speakers(&js, &others)?; // разом: имена могут поменяться местами
        }
        self.apply(r, answers.iter().filter(|a| a.1.is_empty()).map(|a| a.0.clone()).collect());
        Ok(())
    }

    fn apply(self: &Arc<Self>, r: Arc<Review>, same: Vec<String>) {
        let (me, id) = (self.clone(), r.id.clone());
        let mut all = self.applying.lock().unwrap();
        all.retain(|t| !t.1.is_finished());
        all.push((id, places::spawn(move || {
            let say = |text: &str| me.status(&r, text, None, false);
            let _files = me.voices_free().unwrap_or_else(|| {
                say("Сохранено. Правки применятся, когда закончится или остановится запись в работе");
                me.worker.files.lock().unwrap_or_else(|e| e.into_inner())
            }); // по одной и не во время распознавания: голоса общие
            let threads = Some(me.queue.opts().threads).filter(|&n| n > 0).unwrap_or_else(cpu::threads);
            cpu::pin(threads);
            cpu::full_speed();
            // только теперь, дождавшись очереди: запись могли переименовать или распознать заново
            let res = match me.result_of(&r) {
                Ok(res) => res,
                Err(e) => return me.refused(&r, &format!("Правки не применились: {e:#}")),
            };
            if !transcript::edits_fit(&res) {
                return me.refused(&r, "Правки не применились: запись за это время распознана заново. Закройте правки и откройте снова");
            }
            let js = res.path(REVIEW);
            let run = || places::models().and_then(|d| apply::apply(&js, &d, threads, &same, &*me.tools, &say));
            let got = std::panic::catch_unwind(std::panic::AssertUnwindSafe(run)).unwrap_or_else(|_| Err(anyhow!("ошибка в программе")));
            match got {
                Err(e) => {
                    me.restore_draft(&r, &js);
                    me.status(&r, &format!("Правки сохранены, но не применились: {}", why(&e)), Some(false), true);
                    return;
                }
                Ok(a) if !a.unlike.is_empty() => { // голоса не записаны, пока человек не скажет, кто это
                    me.status(&r, "Сохранено. Голоса не записаны: необходимо уточнить участников", Some(false), false);
                    (me.emit)(json!({"type": "review", "id": r.key(), "askNamesakes": a.unlike}));
                }
                Ok(a) => {
                    let trouble = if a.trouble.is_empty() { String::new() } else { format!(". {}", a.trouble) };
                    me.status(&r, &format!("Сохранено и применено {}{trouble}", chrono::Local::now().format("%H:%M")), Some(true), false);
                    (me.emit)(json!({"type": "people"}));
                }
            }
            (me.emit)(json!({"type": "applied"}));
        })));
    }

    /// Не применились: черновик (его убрали при сохранении) – из .review.json. Уже есть новый – не трогать.
    fn restore_draft(&self, r: &Review, js: &Path) {
        let back = || -> Result<()> {
            let res = self.result_of(r)?;
            if !res.path(DRAFT).exists() {
                let mut d: Value = serde_json::from_str(&std::fs::read_to_string(js)?)?;
                d["base"] = json!(current_sig(&res));
                results::write(&res.path(DRAFT), &places::json_line(&d))?;
            }
            Ok(())
        };
        back().ok();
    }

    /// Правки к расшифровке, которой больше нет. r.sig – прежняя: к новой расшифровке они не подойдут и потом.
    fn refused(&self, r: &Review, text: &str) {
        (self.emit)(json!({"type": "review", "id": r.key(), "text": text, "done": false, "failed": true}));
    }

    /// done – действуют сохранённые правки: дальше черновик – к ним; failed – не применились, окно вернёт правкам черновик.
    fn status(&self, r: &Review, text: &str, done: Option<bool>, failed: bool) {
        if done.is_some() {
            if let Ok(res) = self.result_of(r) {
                *r.sig.lock().unwrap() = current_sig(&res);
            }
        }
        (self.emit)(json!({"type": "review", "id": r.key(), "text": text, "done": done, "failed": failed}));
    }
}

/// Черновик к расшифровке sig. Черновик другой (распознали заново, слова другие) не подхватывается.
fn draft_of(res: &Res, sig: &str) -> Option<Value> {
    std::fs::read_to_string(res.path(DRAFT)).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()).filter(|d| d["base"] == sig)
}

fn done(_: ()) -> Value {
    Value::Null
}

/// Отказ, о котором окно говорит этими словами, без «Не удалось сохранить».
#[derive(Debug)]
struct Told(String);
impl std::fmt::Display for Told {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for Told {}

fn applied(r: Result<()>) -> Value {
    match r {
        Ok(()) => json!({"ok": true, "text": "Применяются правки…"}),
        Err(e) if e.is::<Told>() => json!({"ok": false, "text": e.to_string()}),
        Err(e) => json!({"ok": false, "text": format!("Не удалось сохранить: {}", why(&e))}),
    }
}

fn current_sig(res: &Res) -> String {
    transcript::current(res).map_or_else(String::new, |d| transcript::signature(&d))
}

fn with(mut a: Value, more: Value) -> Value {
    if let (Some(a), Value::Object(more)) = (a.as_object_mut(), more) {
        a.extend(more);
    }
    a
}

/// Модель по умолчанию: из настроек, а если там пусто или не из списка – GigaAM.
fn default_model() -> &'static models::Model {
    places::default_model().ok().and_then(|k| models::get(&k)).unwrap_or_else(models::gigaam)
}

fn settings() -> Value {
    match (places::models(), places::recordings()) {
        (Ok(m), Ok(r)) => with(json!({"models_dir": m, "recordings_dir": r, "default_model": default_model().key, "log": journal::file(), "copy": copy_choice()}), places::look()),
        (Err(e), _) | (_, Err(e)) => error(e.to_string()),
    }
}

/// Как копировать расшифровку: последний выбор и свой промпт (пусто – исходный, его знает страница).
fn copy_choice() -> Value {
    let s = places::settings().unwrap_or_default();
    let mode = if s.get("copy_mode").is_some_and(|m| m == "prompt") { "prompt" } else { "text" };
    json!({"mode": mode, "prompt": s.get("copy_prompt").and_then(Value::as_str).unwrap_or("")})
}

fn set_copy(changes: &Value) -> Result<&'static str> {
    let mut new = serde_json::Map::new();
    if let Some(m) = changes["mode"].as_str().filter(|m| ["text", "prompt"].contains(m)) {
        new.insert("copy_mode".into(), json!(m));
    }
    if let Some(p) = changes["prompt"].as_str() {
        new.insert("copy_prompt".into(), json!(p));
    }
    places::save_settings(Value::Object(new))?;
    Ok("")
}

/// Тема, язык, «Меньше движения», «Жидкое стекло» – в настройки: при следующем запуске окно сразу такое.
fn set_look(changes: &Value) -> Result<Value> {
    let bad = changes.as_object().into_iter().flatten().find(|(k, v)| !places::look_values(k).contains(v));
    if let Some((k, _)) = bad {
        return Ok(error(format!("Неизвестная настройка вида: {k}")));
    }
    places::save_settings(changes.clone())?;
    Ok(places::look())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_said_about_added_files() {
        let item = |n: &str| Item::new(PathBuf::from(format!("C:/з/{n}/{n}.m4a")));
        let names = |l: &[&str]| l.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let say = |added: &[&str], dup: &[&str], bad: &[&str], gone: &[&str]| added_message(&Added {
            items: added.iter().map(|n| item(n)).collect(), duplicates: names(dup), unsupported: names(bad), missing: names(gone), failed: vec![],
        });
        assert_eq!(say(&["а"], &[], &[], &[]), "");
        assert_eq!(say(&[], &[], &[], &[]), "Записей не найдено");
        assert_eq!(say(&[], &["а.m4a"], &[], &[]), "Файл уже добавлен в очередь");
        assert_eq!(say(&["а"], &["б.m4a"], &["в.txt"], &[]), "Добавлены: а.m4a. Уже в очереди: б.m4a. Неподдерживаемый формат: в.txt");
        assert_eq!(say(&["а"], &[], &["в.txt"], &[]), "Добавлены: а.m4a. Неподдерживаемый формат: в.txt");
        assert_eq!(say(&["а", "б", "в", "г"], &[], &[], &["д"]), "Добавлены: а.m4a, б.m4a, в.m4a и ещё 1. Не найден: д");
        assert_eq!(say(&[], &[], &["в.txt"], &[]), "Неподдерживаемый формат");
    }
}
