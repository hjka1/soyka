//! Пауза, «Стоп» и продолжение на настоящей записи: SOYKA_HOME (с моделями) и SOYKA_TEST_RECORDING; по желанию
//! SOYKA_TEST_MODEL (whisper-medium) и SOYKA_TEST_DEVICE (vulkan).
//! cargo test --release --test stop -- --ignored --nocapture
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use soyka_probe::pipeline::{Job, Options, Report, Runner, Stop, STAGE_TEXT};
use soyka_probe::{models, places, whisper};

/// Останавливает из другого потока, когда дошло до доли этапа; перед этим – пауза на секунду.
struct At<'a> {
    stage: &'a str,
    share: f64,
    now: String,
    stop: Arc<Stop>,
    seen: u32, // сколько раз сказали о ходе после паузы: на ней должно быть тихо
}

impl Report for At<'_> {
    fn stage(&mut self, name: &str) {
        self.now = name.into();
    }
    fn update(&mut self, done: f64, total: f64, _: &str) {
        if self.now == self.stage && done / total >= self.share {
            self.seen += 1;
            if self.seen == 1 {
                self.stop.pause(true);
                let stop = self.stop.clone();
                std::thread::spawn(move || { std::thread::sleep(Duration::from_secs(1)); stop.now(); });
            }
        }
    }
    fn note(&mut self, text: &str) {
        println!("  {text}");
    }
    fn end(&mut self, text: &str) {
        println!("  {text}");
    }
    fn fail(&mut self, error: &str) {
        panic!("{error}");
    }
}

#[cfg(windows)]
fn memory_mb() -> usize {
    use windows_sys::Win32::System::{ProcessStatus::*, Threading::GetCurrentProcess};
    let mut m = PROCESS_MEMORY_COUNTERS { cb: size_of::<PROCESS_MEMORY_COUNTERS>() as u32, ..Default::default() };
    unsafe { K32GetProcessMemoryInfo(GetCurrentProcess(), &mut m, m.cb) };
    m.PagefileUsage / 1_000_000
}

#[test]
#[ignore]
#[cfg(windows)]
fn pause_stop_continue() {
    let source = PathBuf::from(std::env::var("SOYKA_TEST_RECORDING").unwrap());
    let dir = std::env::temp_dir().join(format!("soyka-stop-{}", std::process::id())).join(source.file_stem().unwrap());
    std::fs::create_dir_all(&dir).unwrap();
    let recording = dir.join(source.file_name().unwrap());
    std::fs::copy(&source, &recording).unwrap();
    whisper::FOLDER.set(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("target").join("release")).unwrap();
    let mut opts = Options { device: std::env::var("SOYKA_TEST_DEVICE").unwrap_or("cpu".into()), ..Default::default() };
    if let Ok(key) = std::env::var("SOYKA_TEST_MODEL") {
        opts.choose(models::get(&key).unwrap());
    }
    let mut runner = Runner::new(opts.clone(), places::models().unwrap());
    let mut go = |stage: &str, share: f64, restart: bool| {
        let stop = Arc::new(Stop::default());
        let mut at = At { stage, share, now: String::new(), stop: stop.clone(), seen: 0 };
        let job = Job { recording: recording.clone(), clusters: 3, people: vec![], restart, speakers: true, tag: opts.tag(), lang: opts.lang.clone() };
        let o = runner.run(&job, &stop, &mut at).unwrap();
        println!("{stage} {share}: остановлено «{}», продолжено {}, память {} МБ", o.stopped, o.resumed, memory_mb());
        assert!(at.seen <= 2, "на паузе шла работа: {}", at.seen);
        o
    };
    let o = go(STAGE_TEXT, 0.4, true);
    assert!(!o.stopped.is_empty() && !o.resumed);
    let mut memory = vec![];
    for share in [0.1, 0.3, 0.2, 0.3] {
        let o = go("Разметка голосов", share, false);
        assert!(!o.stopped.is_empty() && o.resumed);
        memory.push(memory_mb());
    }
    assert!(memory[3] < memory[0] + 60, "память растёт: {memory:?}");
    let o = go("", 0.0, false);
    assert!(o.stopped.is_empty() && o.resumed && o.roles_sec.is_some());
    println!("результат: {}", dir.display());
}
