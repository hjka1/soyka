//! Звук записи через ffmpeg и ffprobe (audio.py): рядом с программой, в её папке ffmpeg или в PATH.
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::Duration;

use anyhow::{anyhow, bail, Result};

use crate::{results, SR};

/// Нажали «Стоп», пока работал ffmpeg.
#[derive(Debug)]
pub struct Cancelled;
impl std::fmt::Display for Cancelled {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("остановлено")
    }
}
impl std::error::Error for Cancelled {}

fn command(name: &str) -> Command {
    let own = std::env::current_exe().ok().and_then(|p| Some(p.parent()?.to_path_buf())).unwrap_or_default();
    let file = format!("{name}{}", std::env::consts::EXE_SUFFIX);
    let path = [own.join("ffmpeg"), own.join("ffmpeg").join("bin"), own].iter().map(|d| d.join(&file)).find(|p| p.is_file());
    let mut c = Command::new(path.unwrap_or_else(|| PathBuf::from(name)));
    c.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut c, 0x0800_0000); // без чёрного окна консоли
    c
}

fn run(name: &str, args: impl FnOnce(&mut Command), cancel: Option<&dyn Fn() -> bool>) -> Result<Output> {
    let mut c = command(name);
    args(&mut c);
    let mut child = c.spawn().map_err(|e| match e.kind() {
        std::io::ErrorKind::NotFound => anyhow!("{name} не найден: установите его (winget install Gyan.FFmpeg) и перезапустите программу"),
        _ => anyhow!("{name} не запустился: {e}"),
    })?;
    // вывод читают отдельные потоки: на битой записи ошибок столько, что труба переполнится и ffmpeg встанет
    fn drain(pipe: Option<impl Read + Send + 'static>) -> std::thread::JoinHandle<Vec<u8>> {
        std::thread::spawn(move || {
            let mut all = vec![];
            if let Some(mut p) = pipe {
                p.read_to_end(&mut all).ok();
            }
            all
        })
    }
    let (stdout, stderr) = (drain(child.stdout.take()), drain(child.stderr.take()));
    while let Some(cancel) = cancel {
        if child.try_wait()?.is_some() {
            break;
        }
        if cancel() {
            child.kill().ok();
            child.wait().ok();
            return Err(Cancelled.into());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let status = child.wait()?;
    Ok(Output { status, stdout: stdout.join().unwrap_or_default(), stderr: stderr.join().unwrap_or_default() })
}

fn why(o: &Output) -> String {
    let err = String::from_utf8_lossy(&o.stderr);
    err.trim().lines().last().map_or_else(|| format!("код {}", o.status.code().unwrap_or(-1)), String::from)
}

const QUIET: [&str; 6] = ["-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i"];

/// Звук записи: 16 кГц, моно. track – номер дорожки записи диктофона.
pub fn read(src: &Path, track: Option<usize>, cancel: &dyn Fn() -> bool) -> Result<Vec<f32>> {
    static N: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    let n = N.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let wav = std::env::temp_dir().join(format!("sayso-{}-{n}.wav", std::process::id()));
    let read = || -> Result<Vec<f32>> {
        let o = run("ffmpeg", |c| {
            c.args(QUIET).arg(src);
            if let Some(t) = track {
                c.args(["-map", &format!("0:a:{t}")]);
            }
            c.args(["-vn", "-ac", "1", "-ar", &SR.to_string(), "-c:a", "pcm_s16le"]).arg(&wav);
        }, Some(cancel))?;
        if !o.status.success() {
            bail!("ffmpeg не смог прочитать звук из {}: {}", results::name(src), why(&o));
        }
        Ok(hound::WavReader::open(&wav)?.into_samples::<i16>().map(|s| s.map(|v| v as f32 / 32768.0)).collect::<Result<_, _>>()?)
    };
    let got = read();
    std::fs::remove_file(&wav).ok();
    got
}

/// Любой формат -> .m4a для плеера окна.
pub fn to_m4a(src: &Path, dst: &Path) -> Result<()> {
    let o = run("ffmpeg", |c| {
        c.args(QUIET).arg(src).args(["-vn", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4"]).arg(dst);
    }, None)?;
    if !o.status.success() {
        bail!("ffmpeg не смог прочитать звук из {}: {}", results::name(src), why(&o));
    }
    Ok(())
}

/// Дорожки -> .m4a. Источники складываются без ослабления, пики срезает лимитер; both – после общей дорожки остаются и сами
/// микрофон со звуком компьютера, помеченные: так распознавание знает, что сказано в микрофон.
pub fn mix(parts: &[PathBuf], out: &Path, both: bool) -> Result<()> {
    let o = run("ffmpeg", |c| {
        c.args(&QUIET[..5]);
        parts.iter().for_each(|p| { c.arg("-i").arg(p); });
        let sum = format!("amix=inputs={}:duration=longest:normalize=0,alimiter=limit=0.97", parts.len());
        if both {
            c.args(["-filter_complex", &format!("[0:a][1:a]{sum}[mix]"), "-map", "[mix]", "-map", "0:a", "-map", "1:a", "-ac", "1", "-c:a", "aac",
                    "-b:a:0", "96k", "-disposition:a:0", "default", "-b:a:1", "64k", "-disposition:a:1", "0", "-b:a:2", "64k", "-disposition:a:2", "0"]);
            for (i, name) in ["mix", "mic", "sys"].iter().enumerate() {
                c.args([format!("-metadata:s:a:{i}"), format!("handler_name=sayso-{name}")]);
            }
        } else {
            if parts.len() > 1 {
                c.args(["-filter_complex", &sum]);
            }
            c.args(["-ac", "1", "-c:a", "aac", "-b:a", "96k"]);
        }
        c.arg(out);
    }, None)?;
    if !o.status.success() {
        bail!("ffmpeg не собрал запись: {}", String::from_utf8_lossy(&o.stderr).trim());
    }
    Ok(())
}

fn probe(src: &Path, args: &[&str]) -> Option<String> {
    let o = run("ffprobe", |c| { c.args(["-v", "error"]).args(args).args(["-of", "csv=p=0"]).arg(src); }, None).ok()?;
    o.status.success().then(|| String::from_utf8_lossy(&o.stdout).into_owned())
}

/// Длина записи в секундах; None – не узнать.
pub fn duration(src: &Path) -> Option<f64> {
    probe(src, &["-show_entries", "format=duration"])?.trim().parse().ok()
}

/// Дорожки записи диктофона: номера общей, микрофона и звука компьютера; None – обычная запись.
pub fn tracks(src: &Path) -> Option<[usize; 3]> {
    let out = probe(src, &["-select_streams", "a", "-show_entries", "stream_tags=handler_name"])?;
    let at = |n: &str| out.lines().position(|l| l.trim() == format!("sayso-{n}"));
    Some([at("mix")?, at("mic")?, at("sys")?])
}
