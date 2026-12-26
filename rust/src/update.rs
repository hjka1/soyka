//! Обновление программы: узнать на GitHub о новой версии, скачать её установщик, проверить подпись и запустить его, когда
//! окно закроется. Сама ничего не скачивает и не ставит – только по кнопке. Подписывает установщик сборка релиза, README.md.
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};

use anyhow::{bail, Context, Result};
use minisign_verify::{PublicKey, Signature};
use semver::Version;
use serde_json::{json, Value};

use crate::queue::Emit;
use crate::tools::Tools;
use crate::{journal, places};

const NOW: &str = env!("CARGO_PKG_VERSION");
const RELEASES: &str = "https://github.com/hjka1/soyka/releases";

// другие адрес и ключ – только при сборке: проверить обновление целиком на своём компьютере
const FEED: &str = match option_env!("SOYKA_UPDATE_FEED") { Some(u) => u, None => "https://github.com/hjka1/soyka/releases/latest/download/latest.json" };
/// Открытая половина ключа, которым подписаны установщики. Сменить её – значит оставить прежние версии без обновлений.
#[cfg(not(test))]
const KEY: &str = match option_env!("SOYKA_UPDATE_KEY") { Some(k) => k, None => "RWQGA39y1MPp/5sqAW3BYUe3Jm6sjOx7oWbfWygUb/GotZe5gIHf8Kx6" };
#[cfg(test)]
const KEY: &str = "RWSlby7wOOfMzUwCdjDIgeWX+KHk2K5SNI8qrVLMYEC6Z9jzbiW+DKQ8";

/// Версия на GitHub, которая новее этой.
#[derive(Clone, Debug, PartialEq)]
struct Release {
    version: String,
    url: String,
    signature: String,
    size: u64,
}

#[derive(Default)]
struct State {
    kind: &'static str, // "" – ещё не проверяли, checking, fresh – новее нет, found, loading, ready – скачано
    next: Option<Release>,
    pct: u64,
    error: String,
    cancel: bool,
    looking: bool,
    asked: bool,            // пока шла своя проверка, нажали «Проверить»
    updated: bool,          // первый запуск после обновления
    file: Option<PathBuf>,  // скачанный установщик
    run: Option<PathBuf>,   // его запустить, когда окно закроется
}

pub struct Updates {
    tools: Arc<dyn Tools>,
    emit: Emit,
    state: Mutex<State>,
    order: Mutex<()>, // события – по порядку перемен
}

/// latest.json релиза -> версия, если она новее этой.
fn newer(feed: &str) -> Result<Option<Release>> {
    let all: Value = serde_json::from_str(feed)?;
    let version = Version::parse(all["version"].as_str().unwrap_or("")).context("номер версии")?;
    if version <= Version::parse(NOW)? {
        return Ok(None);
    }
    let one = &all["platforms"]["windows-x86_64"];
    let text = |k: &str| one[k].as_str().map(String::from).with_context(|| format!("нет {k}"));
    Ok(Some(Release { version: version.to_string(), url: text("url")?, signature: text("signature")?, size: one["size"].as_u64().unwrap_or(0) }))
}

/// Установщик подписан ключом программы, и подпись – именно этой версии: старый под видом нового не пройдёт. Ошибка – не прочитался.
fn check(file: &Path, r: &Release) -> Result<bool> {
    let data = std::fs::read(file)?;
    let genuine = || -> Result<()> {
        let sign = Signature::decode(&String::from_utf8(base64(&r.signature)?)?)?;
        PublicKey::from_base64(KEY)?.verify(&data, &sign, false)?;
        if !sign.trusted_comment().split('\t').any(|p| p.strip_prefix("version:") == Some(&r.version)) {
            bail!("подписана другая версия");
        }
        Ok(())
    };
    Ok(genuine().inspect_err(|e| journal::write(&format!("ОШИБКА, подпись обновления {}: {e:#}", r.version))).is_ok())
}

fn base64(text: &str) -> Result<Vec<u8>> {
    const ABC: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let (mut out, mut bits, mut n) = (vec![], 0u32, 0);
    for c in text.trim().trim_end_matches('=').bytes() {
        bits = bits << 6 | ABC.iter().position(|&a| a == c).context("не base64")? as u32;
        n += 6;
        if n >= 8 {
            n -= 8;
            out.push((bits >> n) as u8);
            bits &= (1 << n) - 1;
        }
    }
    Ok(out)
}

/// Почему GitHub не ответил – без адресов и номеров: они в журнале.
fn why(e: &anyhow::Error) -> String {
    match e.downcast_ref() {
        Some(ureq::Error::Status(code, _)) => format!("GitHub ответил ошибкой {code}"),
        Some(ureq::Error::Transport(_)) => "нет связи с GitHub".into(),
        None => format!("{e}"),
    }
}

fn folder() -> PathBuf {
    places::home().join("updates")
}

/// Искать новую версию самой, при запуске.
fn auto() -> bool {
    places::settings().ok().and_then(|s| s.get("check_updates")?.as_bool()).unwrap_or(true)
}

/// Запустить установщик: окно с ходом установки, без вопросов, потом – снова программа.
pub fn run(setup: &Path) -> std::io::Result<()> {
    Command::new(setup).args(["/P", "/UPDATE", "/R"]).current_dir(setup.parent().unwrap()).spawn().map(|_| ())
}

impl Updates {
    pub fn new(tools: Arc<dyn Tools>, emit: Emit) -> Arc<Self> {
        Arc::new(Self { tools, emit, state: Default::default(), order: Default::default() })
    }

    fn show(&self, s: &State) -> Value {
        let next = s.next.as_ref();
        json!({"kind": s.kind, "version": NOW, "next": next.map_or("", |r| &r.version), "mb": next.map_or(0, |r| r.size / 1_000_000),
               "pct": s.pct, "error": s.error, "updated": s.updated, "auto": auto(), "installed": self.tools.installed()})
    }

    pub fn now(&self) -> Value {
        self.show(&self.state.lock().unwrap())
    }

    fn change(&self, change: impl FnOnce(&mut State)) {
        self.change_if(|s| {
            change(s);
            true
        });
    }

    /// Изменить состояние и, если change ответит true, сказать окну. События приходят в том же порядке, что и перемены.
    fn change_if(&self, change: impl FnOnce(&mut State) -> bool) {
        let _order = self.order.lock().unwrap();
        let mut e = {
            let mut s = self.state.lock().unwrap();
            if !change(&mut s) {
                return;
            }
            self.show(&s)
        };
        e["type"] = json!("update");
        (self.emit)(e);
    }

    /// При запуске программы: узнать, не обновилась ли она, и поискать новую версию.
    pub fn start(self: &Arc<Self>) {
        self.remember();
        if auto() {
            let me = self.clone();
            places::spawn(move || me.look(true));
        }
    }

    /// Прошлый запуск был прежней версией – программа обновилась: установщик больше не нужен.
    fn remember(&self) {
        let Ok(s) = places::settings() else { return }; // испорченные настройки не трогать: о них скажет окно
        let was = s.get("version").and_then(Value::as_str).unwrap_or("");
        if was == NOW {
            return;
        }
        let older = |v: &str| Version::parse(v).is_ok_and(|v| Version::parse(NOW).is_ok_and(|now| v < now));
        if older(was) {
            journal::write(&format!("Программа обновлена: {was} -> {NOW}"));
            self.state.lock().unwrap().updated = true;
            std::fs::remove_dir_all(folder()).ok();
        }
        places::save_settings(json!({"version": NOW})).ok();
    }

    /// Есть ли новая версия. quiet – проверка сама по себе: о неудаче только в журнал.
    pub fn look(&self, quiet: bool) {
        let mut was = None;
        self.change_if(|s| { // всё сразу: иначе идущая проверка успеет ответить раньше, чем встанет «checking»
            if !self.tools.installed() || ["loading", "ready"].contains(&s.kind) {
                return false;
            }
            s.asked |= !quiet;
            was = (!s.looking).then_some(s.kind);
            s.looking = true;
            if !quiet {
                s.kind = "checking";
                s.error.clear();
            }
            !quiet // своей проверкой окно не беспокоить: «Обновить» над настройками не должна мигать
        });
        let Some(was) = was else { return }; // проверять нечего или проверка уже идёт – она и ответит
        let got = self.tools.page(FEED).and_then(|t| newer(&t).context("ответ GitHub не прочитался"));
        match &got {
            Ok(Some(r)) => journal::write(&format!("Есть новая версия: {}", r.version)),
            Ok(None) => {}
            Err(e) => journal::write(&format!("Новая версия не проверилась: {e:#}")),
        }
        self.change_if(|s| {
            s.looking = false;
            let asked = std::mem::take(&mut s.asked);
            match got {
                Ok(next) => if s.kind == was || s.kind == "checking" { // не начали скачивать прежнюю
                    s.kind = if next.is_some() { "found" } else { "fresh" };
                    s.next = next;
                    s.error.clear();
                },
                Err(e) if asked => (s.kind, s.error) = (was, format!("Не удалось проверить обновления: {}", why(&e))),
                Err(_) => return false,
            }
            true
        });
    }

    pub fn set_auto(&self, on: bool) -> Result<()> {
        places::save_settings(json!({"check_updates": on}))?;
        self.change(|_| {});
        Ok(())
    }

    /// Скачать найденную версию, в фоне.
    pub fn download(self: &Arc<Self>) {
        let mut go = None;
        self.change(|s| if s.kind == "found" {
            go = s.next.clone();
            (s.kind, s.pct, s.cancel) = ("loading", 0, false);
            s.error.clear();
        });
        if let Some(r) = go {
            let me = self.clone();
            places::spawn(move || {
                let got = me.fetch(&r);
                me.change(|s| match got {
                    Ok(Some(file)) => (s.kind, s.file) = ("ready", Some(file)),
                    Ok(None) => s.kind = "found",
                    Err(e) => {
                        journal::write(&format!("ОШИБКА, обновление не скачалось: {e:#}"));
                        (s.kind, s.error) = ("found", format!("Обновление не скачалось: {e:#}"));
                    }
                });
            });
        }
    }

    /// None – отменили.
    fn fetch(&self, r: &Release) -> Result<Option<PathBuf>> {
        let name = format!("Soyka_{}_x64-setup.exe", r.version);
        let dst = folder().join(&name);
        for e in std::fs::read_dir(folder()).into_iter().flatten().flatten() { // от версий, которые так и не поставили
            if !e.file_name().to_string_lossy().starts_with(&name) {
                std::fs::remove_file(e.path()).ok();
            }
        }
        if check(&dst, r).unwrap_or(false) {
            return Ok(Some(dst));
        }
        let done = self.tools.save(&r.url, &dst, &|p| check(p, r), &mut |n| {
            let pct = (n * 100).checked_div(r.size).unwrap_or(0).min(100);
            let (new, cancel) = { let s = self.state.lock().unwrap(); (s.pct != pct, s.cancel) };
            if new {
                self.change(|s| s.pct = pct);
            }
            !cancel
        })?;
        Ok(done.then_some(dst))
    }

    pub fn cancel(&self) {
        self.state.lock().unwrap().cancel = true;
    }

    /// Поставить скачанное, когда окно закроется. "" – можно закрывать.
    pub fn arm(&self) -> String {
        let (file, r) = {
            let s = self.state.lock().unwrap();
            let (Some(f), Some(r)) = (s.file.clone().filter(|_| s.kind == "ready"), s.next.clone()) else { return "Обновление ещё не скачано".into() };
            (f, r)
        };
        if !check(&file, &r).unwrap_or(false) { // файл мог удалить или испортить кто угодно
            let text = "Обновление не установлено: подпись обновления не подошла. Скачайте его ещё раз".to_string();
            self.change(|s| (s.kind, s.file, s.error) = ("found", None, text.clone()));
            return text;
        }
        journal::write(&format!("Устанавливается версия {}", r.version));
        self.state.lock().unwrap().run = Some(file);
        String::new()
    }

    /// Что запустить после закрытия окна.
    pub fn armed(&self) -> Option<PathBuf> {
        self.state.lock().unwrap().run.clone()
    }

    /// Страница «что нового» в найденной версии.
    pub fn news(&self) -> String {
        self.state.lock().unwrap().next.as_ref().map_or(RELEASES.into(), |r| format!("{RELEASES}/tag/v{}", r.version))
    }
}
