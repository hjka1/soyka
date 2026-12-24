//! soyka-probe <запись> [--model whisper-medium] [--lang ru] [--speakers] [--clusters N] [--device cpu|vulkan] [--force] – то же, что очередь окна, без окна.
//! soyka-probe --bring <папка данных прежней версии> – забрать голоса, имя и настройки (bring.rs).
//! Папка данных (модели, голоса, журнал) – SOYKA_HOME, иначе %LOCALAPPDATA%\soyka-rust. Копия записи – в своей папке рядом.
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{bail, Context, Result};
use soyka_probe::pipeline::{self, Job, Options, Report, Runner, Stop};
use soyka_probe::progress::Progress;
use soyka_probe::{bring, models, places, results};

const USAGE: &str = "soyka-probe <запись> [--model whisper-medium] [--lang ru] [--speakers] [--clusters N] [--device cpu|vulkan] [--force]\nsoyka-probe --bring <папка данных прежней версии>";

struct Terminal {
    file: Progress,
    shown: String,
}

impl Report for Terminal {
    fn stage(&mut self, name: &str) {
        self.file.stage(name);
        println!("  {name}");
    }
    fn update(&mut self, done: f64, total: f64, what: &str) {
        self.file.update(done, total, what);
        let line = format!("{:.0}%", if total > 0.0 { done / total * 100.0 } else { 0.0 });
        if line != self.shown {
            println!("      {line} {what}");
            self.shown = line;
        }
    }
    fn note(&mut self, text: &str) {
        println!("  {text}");
    }
    fn end(&mut self, text: &str) {
        self.file.end(text);
        println!("{text}");
    }
    fn fail(&mut self, error: &str) {
        self.file.fail(error);
    }
}

fn main() -> Result<()> {
    let mut job = Job { recording: PathBuf::new(), clusters: -1, people: vec![], restart: false, speakers: false, tag: String::new(), lang: String::new() };
    let mut opts = Options::default();
    let mut it = std::env::args_os().skip(1);
    while let Some(x) = it.next() {
        let mut value = || it.next().map(|v| v.to_string_lossy().into_owned()).with_context(|| format!("{}: нет значения", x.to_string_lossy()));
        match x.to_str() {
            Some("--speakers") => job.speakers = true,
            Some("--force") => job.restart = true,
            Some("--clusters") => job.clusters = value()?.parse().context("--clusters: нужно число")?,
            Some("--device") => opts.device = value()?,
            Some("--lang") => opts.lang = value()?,
            Some("--bring") => {
                for line in bring::bring(&std::path::absolute(value()?)?, &places::home())? {
                    println!("{line}");
                }
                return Ok(());
            }
            Some("--model") => {
                let key = value()?;
                let all = || models::MODELS.iter().map(|m| m.key).collect::<Vec<_>>().join(", ");
                opts.choose(models::get(&key).with_context(|| format!("нет модели {key}. Есть: {}", all()))?);
            }
            Some(s) if s.starts_with("--") => bail!("неизвестный ключ {s}\n{USAGE}"),
            _ => job.recording = x.into(),
        }
    }
    if !job.recording.is_file() {
        bail!("нет такой записи\n{USAGE}");
    }
    if let Some(m) = models::get(&opts.tag()) {
        if m.language_free() {
            opts.lang = "auto".into();
        } else if !m.speaks(&opts.lang) {
            bail!("{} не знает языка «{}»", m.title, opts.lang);
        }
    }
    job.recording = results::place(&job.recording)?;
    (job.tag, job.lang) = (opts.tag(), opts.lang.clone());
    let mut report = Terminal { file: Progress::new(&job.recording, pipeline::stages(&job)), shown: String::new() };
    let o = Runner::new(opts, places::models()?).run(&job, &Arc::new(Stop::default()), &mut report)?;
    println!("Текст за {:.1} с, спикеры за {:.1} с", o.text_sec, o.roles_sec.unwrap_or(0.0));
    Ok(())
}
