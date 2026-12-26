//! Окно soyka: страница ui/app.html и мост к ней. Что страница может попросить – в ../src/api.rs.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};

use soyka_probe::api::{Api, Dialogs};
use soyka_probe::{journal, places, results, update};
use serde_json::Value;
use tauri::webview::PageLoadEvent;
use tauri::{Manager, Theme, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

const BACK_DARK: (u8, u8, u8) = (6, 11, 24); // --background в ui/soyka-ui.css
const BACK_LIGHT: (u8, u8, u8) = (223, 232, 246);
const OTHER_WAIT: Duration = Duration::from_secs(90); // закрываясь, программа доделывает своё – до минуты

/// Страница писалась для pywebview: тот же window.pywebview.api и событие готовности. Перетащенные файлы уходят
/// сообщением WebView2: путь файла странице не виден, а программе – да (dropped_files).
const BRIDGE: &str = r#"
window.pywebview = {api: new Proxy({}, {get: (_, name) => (...args) => window.__TAURI_INTERNALS__.invoke("call", {name, args})})};
const trouble = text => window.__TAURI_INTERNALS__.invoke("call", {name: "page_error", args: [String(text)]}).catch(() => {});
addEventListener("error", e => trouble(`${e.message} (${String(e.filename).split("/").pop().split("?")[0]}:${e.lineno})`));
addEventListener("unhandledrejection", e => trouble(e.reason && e.reason.stack || e.reason));
addEventListener("DOMContentLoaded", () => {
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => {
    if (![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault();
    chrome.webview.postMessageWithAdditionalObjects("soyka-drop", [...e.dataTransfer.files]);
  });
  setTimeout(() => dispatchEvent(new Event("pywebviewready")));
});
"#;

type Shown = Arc<OnceLock<WebviewWindow>>;

struct Pick(Shown);

impl Pick {
    fn dialog(&self) -> rfd::FileDialog {
        let d = rfd::FileDialog::new();
        match self.0.get() { Some(w) => d.set_parent(w), None => d }
    }
}

impl Dialogs for Pick {
    fn files(&self) -> Vec<PathBuf> {
        let kinds: Vec<&str> = results::MEDIA.to_vec();
        self.dialog().add_filter(places::word("Записи", "Recordings"), &kinds).add_filter(places::word("Все файлы", "All files"), &["*"]).pick_files().unwrap_or_default()
    }
    fn folder(&self, from: &Path) -> Option<PathBuf> {
        let d = self.dialog();
        if from.is_dir() { d.set_directory(from) } else { d }.pick_folder()
    }
    fn close(&self) {
        if let Some(w) = self.0.get() {
            w.close().ok(); // дальше – как от крестика, CloseRequested
        }
    }
}

/// Каждый вызов – в своём потоке: скачивание, выбор файлов и проверка видеокарт не держат окно.
#[tauri::command]
async fn call(w: WebviewWindow, api: tauri::State<'_, Arc<Api>>, name: String, args: Vec<Value>) -> Result<Value, String> {
    if name == "frame" {
        frame(&w, args.first() == Some(&Value::Bool(true)));
        return Ok(Value::Null);
    }
    let api = api.inner().clone();
    tauri::async_runtime::spawn_blocking(move || api.call(&name, args)).await.map_err(|e| e.to_string())?.map_err(|e| format!("{e:#}"))
}

/// Без меню и горячих клавиш браузера: F5 и «Назад» увели бы из окна.
#[cfg(windows)]
fn webview_setup(w: &WebviewWindow, api: Arc<Api>) -> tauri::Result<()> {
    use webview2_com::Microsoft::Web::WebView2::Win32::*;
    use webview2_com::{take_pwstr, WebMessageReceivedEventHandler};
    use windows_core::{Interface, PWSTR};

    /// Пути перетащенных файлов; None – сообщение не наше.
    unsafe fn dropped_files(args: &ICoreWebView2WebMessageReceivedEventArgs) -> windows_core::Result<Option<Vec<PathBuf>>> {
        let mut text = PWSTR::null();
        args.TryGetWebMessageAsString(&mut text)?;
        if take_pwstr(text) != "soyka-drop" {
            return Ok(None);
        }
        let (all, mut n, mut out) = (args.cast::<ICoreWebView2WebMessageReceivedEventArgs2>()?.AdditionalObjects()?, 0, vec![]);
        all.Count(&mut n)?;
        for i in 0..n {
            let mut path = PWSTR::null();
            if let Ok(f) = all.GetValueAtIndex(i)?.cast::<ICoreWebView2File>() {
                f.Path(&mut path)?;
                out.push(PathBuf::from(take_pwstr(path)));
            }
        }
        out.retain(|p| !p.as_os_str().is_empty());
        Ok(Some(out))
    }

    w.with_webview(move |v| {
        // SAFETY: вызовы WebView2 – в потоке окна, как он и требует
        let set = || unsafe {
            let web = v.controller().CoreWebView2()?;
            let s = web.Settings()?;
            s.SetAreDefaultContextMenusEnabled(false)?;
            s.SetIsStatusBarEnabled(false)?;
            s.cast::<ICoreWebView2Settings3>()?.SetAreBrowserAcceleratorKeysEnabled(false)?;
            let got = WebMessageReceivedEventHandler::create(Box::new(move |_, args| {
                if let Some(Ok(Some(paths))) = args.map(|a| dropped_files(&a)) {
                    let api = api.clone();
                    std::thread::spawn(move || api.dropped(&paths)); // большие файлы копируются в свою папку не сразу
                }
                Ok(())
            }));
            web.add_WebMessageReceived(&got, &mut 0)
        };
        if let Err(e) = set() {
            journal::write(&format!("ОШИБКА WebView2: {e}"));
        }
    })
}

/// Верхняя полоса окна – цвета темы программы (Windows 11; в Windows 10 – просто тёмная или светлая).
/// Кнопки и всё поведение полосы – системные.
fn frame(w: &WebviewWindow, dark: bool) {
    #[cfg(windows)]
    if let Ok(h) = w.hwnd() {
        use windows_sys::Win32::Graphics::Dwm::*;
        let (back, text) = if dark { (BACK_DARK, (199, 210, 232)) } else { (BACK_LIGHT, (28, 42, 70)) };
        let bgr = |(r, g, b): (u8, u8, u8)| u32::from_le_bytes([r, g, b, 0]);
        for (what, v) in [(DWMWA_USE_IMMERSIVE_DARK_MODE, dark as u32), (DWMWA_CAPTION_COLOR, bgr(back)), (DWMWA_BORDER_COLOR, DWMWA_COLOR_NONE), (DWMWA_TEXT_COLOR, bgr(text))] {
            // SAFETY: v живёт до конца вызова; чего Windows не умеет, от того она откажется
            unsafe { DwmSetWindowAttribute(h.0 as _, what as u32, (&raw const v).cast(), 4) };
        }
    }
}

/// Сразу, без выгрузки библиотек: поток распознавания, застрявший внутри видеокарты, не дал бы программе закрыться.
fn quit() {
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::System::Threading::{GetCurrentProcess, TerminateProcess};
        TerminateProcess(GetCurrentProcess(), 0);
    }
    std::process::exit(0);
}

/// Показать окно уже открытой программы. false – показывать нечего: она ещё открывается или уже закрывается.
#[cfg(windows)]
fn show_other() -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::*;
    let Some((pid, id)) = places::claimed_by() else { return false };
    let (w, mut owner) = (id as windows_sys::Win32::Foundation::HWND, 0);
    // SAFETY: номер окна мог устареть – Windows ответит, что такого нет или что оно чужое
    unsafe {
        GetWindowThreadProcessId(w, &mut owner);
        if owner != pid || IsWindowVisible(w) == 0 {
            return false;
        }
        if IsIconic(w) != 0 {
            ShowWindow(w, SW_RESTORE);
        }
        SetForegroundWindow(w);
    }
    true
}

#[cfg(not(windows))]
fn show_other() -> bool {
    false
}

/// Программа – одна. Уже открыта – показать её окно; закрывается (дописывает место записи, сводит дорожки) – дождаться.
/// None – эта копия не нужна.
fn only_one() -> Option<Option<places::Claim>> {
    let t = Instant::now();
    loop {
        match places::claim() {
            Ok(Some(mine)) => return Some(Some(mine)),
            Err(e) => { // метку не поставить – не повод не открыться
                journal::write(&format!("ОШИБКА, метка запущенной программы: {e}"));
                return Some(None);
            }
            Ok(None) if show_other() => return None,
            Ok(None) if t.elapsed() > OTHER_WAIT => {
                rfd::MessageDialog::new().set_title("Soyka").set_description(places::word("Soyka уже открыта и ещё заканчивает работу. Откройте её чуть позже", "Soyka is already open and still finishing its work. Open it a bit later")).show();
                return None;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(200)),
        }
    }
}

fn main() {
    let Some(claim) = only_one() else { return };
    journal::write(&format!("soyka {} открыта", env!("CARGO_PKG_VERSION")));
    std::panic::set_hook(Box::new(|e| journal::write(&format!("ОШИБКА в программе: {e}"))));
    let (shown, closing): (Shown, Arc<AtomicBool>) = Default::default();
    let emit = {
        let (shown, closing) = (shown.clone(), closing.clone());
        Arc::new(move |e: Value| {
            if let Some(w) = shown.get().filter(|_| !closing.load(Ordering::Relaxed)) {
                w.eval(format!("window.soyka && soyka.event({e})")).ok(); // окно закрывается – сказать некому
            }
        })
    };
    let api = match Api::new(emit, Box::new(Pick(shown.clone()))) {
        Ok(a) => a,
        Err(e) => {
            journal::write(&format!("ОШИБКА, не запустилось: {e:#}"));
            rfd::MessageDialog::new().set_title("Soyka").set_description(format!("{}: {e:#}", places::word("Не запустилось", "Couldn't start"))).show();
            return;
        }
    };
    let app = tauri::Builder::default().manage(api.clone()).invoke_handler(tauri::generate_handler![call]).setup(move |app| {
        let look = places::look(); // вид – в адресе: страница ставит его до первого показа
        let url = format!("app.html?v={}&theme={}&lang={}&calm={}&glass={}", env!("CARGO_PKG_VERSION"), look["theme"].as_str().unwrap_or("auto"),
                          look["lang"].as_str().unwrap_or("ru"), (look["calm"] == true) as u8, (look["glass"] == true) as u8);
        let w = WebviewWindowBuilder::new(app, "main", WebviewUrl::App(url.into()))
            .title("Soyka").inner_size(1320.0, 820.0).min_inner_size(1040.0, 620.0).center()
            .data_directory(places::home().join("webview"))
            .disable_drag_drop_handler() // иначе Tauri забирает перетаскивание себе и участников диктофона не перетащить
            .initialization_script(BRIDGE)
            .visible(false) // до загрузки страницы: не мигать пустым
            .on_page_load(|w, e| if e.event() == PageLoadEvent::Finished { w.show().ok(); })
            .build()?;
        let dark = look["theme"] == "dark" || look["theme"] == "auto" && matches!(w.theme(), Ok(Theme::Dark));
        w.set_background_color(Some(if dark { BACK_DARK } else { BACK_LIGHT }.into()))?;
        frame(&w, dark);
        #[cfg(windows)]
        {
            webview_setup(&w, api.clone())?;
            if let Some(mut mine) = claim {
                mine.window(w.hwnd()?.0 as isize);
                app.manage(mine); // метка – до конца программы
            }
        }
        shown.set(w.clone()).ok();
        api.watch_updates();
        let asked = AtomicBool::new(false);
        w.clone().on_window_event(move |e| {
            if let WindowEvent::CloseRequested { api: close, .. } = e {
                close.prevent_close();
                if !asked.swap(true, Ordering::Relaxed) {
                    let (api, w, closing) = (api.clone(), w.clone(), closing.clone());
                    std::thread::spawn(move || {
                        api.ask_page();
                        closing.store(true, Ordering::Relaxed);
                        w.hide().ok(); // место записи сохраняется до 20 секунд: не висеть всё это время «Не отвечает»
                        api.close();
                        journal::write("soyka закрыта");
                        if let Some(Err(e)) = api.update_to_run().map(|setup| update::run(&setup)) {
                            journal::write(&format!("ОШИБКА, установщик обновления: {e}"));
                            rfd::MessageDialog::new().set_title("Soyka").set_description(format!("{}: {e}", places::word("Обновление не запустилось", "The update didn't start"))).show();
                        }
                        quit();
                    });
                }
            }
        });
        Ok(())
    }).run(tauri::generate_context!());
    if let Err(e) = app {
        journal::write(&format!("ОШИБКА, окно не открылось: {e}"));
        rfd::MessageDialog::new().set_title("Soyka").set_description(format!("{}: {e}", places::word("Окно не открылось", "The window didn't open"))).show();
    }
}
