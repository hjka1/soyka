//! Звук записей для плеера окна: свой http-сервер на 127.0.0.1 с перемоткой и случайным адресом (player.py).
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use anyhow::Result;
use serde_json::{json, Value};
use sha1::{Digest, Sha1};

use crate::audio;

type Find = Arc<dyn Fn(&str) -> Option<PathBuf> + Send + Sync>;

/// Что окно играет само; остальное перекодируется в .m4a во временной папке.
const TYPES: [(&str, &str); 8] = [("m4a", "audio/mp4"), ("mp4", "video/mp4"), ("mp3", "audio/mpeg"), ("wav", "audio/wav"), ("ogg", "audio/ogg"),
                                  ("flac", "audio/flac"), ("aac", "audio/aac"), ("webm", "video/webm")];

fn kind(p: &Path) -> Option<&'static str> {
    let ext = p.extension()?.to_string_lossy().to_lowercase();
    TYPES.iter().find(|t| t.0 == ext).map(|t| t.1)
}

pub struct Player {
    find: Find,
    base: String, // http://127.0.0.1:порт/токен
    cache: PathBuf,
    converting: Mutex<()>, // одна перекодировка за раз: второй запрос того же файла ждёт готовый
}

impl Player {
    /// find: id записи -> её файл сейчас (после переименования тот же адрес ведёт к новому имени).
    pub fn new(find: Find) -> Result<Self> {
        let server = TcpListener::bind("127.0.0.1:0")?;
        let mut token = [0u8; 16];
        getrandom::fill(&mut token).map_err(|e| anyhow::anyhow!("{e}"))?; // чужие страницы и программы адрес не угадают
        let token: String = token.iter().map(|b| format!("{b:02x}")).collect();
        let cache = std::env::temp_dir().join(format!("sayso-player-{token}"));
        let base = format!("http://{}/{token}", server.local_addr()?);
        let (f, c) = (find.clone(), cache.clone());
        std::thread::spawn(move || {
            for s in server.incoming().flatten() {
                let (f, c, token) = (f.clone(), c.clone(), token.clone());
                std::thread::spawn(move || serve(s, &token, &f, &c).ok()); // плеер перемотал или закрылся – не ошибка
            }
        });
        Ok(Self { find, base, cache, converting: Mutex::new(()) })
    }

    /// {"url"} или {"error"}; convert – перекодировать, даже если формат окно вроде бы играет.
    pub fn source(&self, id: &str, convert: bool) -> Value {
        let Some(p) = (self.find)(id) else { return json!({"error": "Записи нет в очереди"}) };
        if !p.is_file() {
            return json!({"error": "Файла записи нет"});
        }
        if kind(&p).is_some() && !convert {
            return json!({"url": format!("{}/a/{id}", self.base)});
        }
        match self.converted(&p) {
            Ok(name) => json!({"url": format!("{}/t/{name}", self.base)}),
            Err(e) => json!({"error": e.to_string()}),
        }
    }

    fn converted(&self, p: &Path) -> Result<String> {
        let m = p.metadata()?;
        let sig = Sha1::digest(format!("{}|{}|{:?}", p.display(), m.len(), m.modified()?));
        let name = sig.iter().take(10).map(|b| format!("{b:02x}")).collect::<String>() + ".m4a";
        let _one = self.converting.lock().unwrap();
        let out = self.cache.join(&name);
        if !out.exists() {
            std::fs::create_dir_all(&self.cache)?;
            let tmp = out.with_extension("part");
            audio::to_m4a(p, &tmp)?;
            std::fs::rename(tmp, out)?;
        }
        Ok(name)
    }

    /// Убрать перекодированное: своя временная папка этого запуска.
    pub fn close(&self) {
        std::fs::remove_dir_all(&self.cache).ok();
    }
}

/// «bytes=5-», «bytes=5-9», «bytes=-3» -> (с, по); None – весь файл или не понять.
fn range(header: &str, size: u64) -> Option<(u64, u64)> {
    let (a, b) = header.strip_prefix("bytes=")?.split_once('-')?;
    Some(match (a.parse::<u64>().ok(), b.parse::<u64>().ok()) {
        (Some(a), b) => (a, b.unwrap_or(u64::MAX).min(size.saturating_sub(1))),
        (None, Some(n)) => (size.saturating_sub(n), size.saturating_sub(1)),
        _ => return None,
    })
}

fn serve(mut s: TcpStream, token: &str, find: &Find, cache: &Path) -> std::io::Result<()> {
    let mut lines = BufReader::new(s.try_clone()?).take(1 << 16).lines();
    let first = lines.next().unwrap_or(Ok(String::new()))?;
    let mut wanted = String::new();
    for l in lines {
        let l = l?;
        if l.is_empty() {
            break;
        }
        if let Some((_, v)) = l.split_once(':').filter(|h| h.0.eq_ignore_ascii_case("range")) {
            wanted = v.trim().into();
        }
    }
    let parts: Vec<&str> = first.split(' ').nth(1).unwrap_or("").split('?').next().unwrap().split('/').collect();
    let file = || match parts[..] {
        ["", t, "a", id] if t == token => find(id),
        ["", t, "t", name] if t == token && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '.') => Some(cache.join(name)),
        _ => None,
    };
    let Some((path, size)) = file().and_then(|p| Some((p.clone(), p.metadata().ok()?.len()))) else {
        return s.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    };
    let part = range(&wanted, size);
    let (start, end) = part.unwrap_or((0, size.saturating_sub(1)));
    if start > end || start >= size {
        return write!(s, "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    }
    let (status, more) = if part.is_some() { ("206 Partial Content", format!("Content-Range: bytes {start}-{end}/{size}\r\n")) } else { ("200 OK", String::new()) };
    write!(s, "HTTP/1.1 {status}\r\nContent-Type: {}\r\nAccept-Ranges: bytes\r\nContent-Length: {}\r\nCache-Control: no-store\r\n{more}Connection: close\r\n\r\n",
           kind(&path).unwrap_or("application/octet-stream"), end - start + 1)?;
    let (mut pos, mut buf) = (start, vec![0; 1 << 18]);
    while pos <= end { // файл открыт только на время куска: плеер не мешает переименованию
        let mut f = std::fs::File::open(file().unwrap_or_else(|| path.clone()))?;
        f.seek(SeekFrom::Start(pos))?;
        let n = f.read(&mut buf[..((end - pos + 1) as usize).min(1 << 18)])?;
        drop(f);
        if n == 0 {
            break;
        }
        s.write_all(&buf[..n])?;
        pos += n as u64;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::results;

    fn get(url: &str, range: &str) -> String {
        let (host, path) = url.strip_prefix("http://").unwrap().split_once('/').unwrap();
        let mut s = TcpStream::connect(host).unwrap();
        write!(s, "GET /{path} HTTP/1.1\r\nRange: {range}\r\n\r\n").unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).unwrap();
        out
    }

    #[test]
    fn a_piece_of_the_recording_and_only_by_the_secret_address() {
        let rec = results::recording_file(&crate::testing::folder("player").join("В.m4a"), ".m4a");
        results::write(&rec, "0123456789").unwrap();
        let file = rec.clone();
        let p = Player::new(Arc::new(move |id| (id == "7").then(|| file.clone()))).unwrap();
        let url = p.source("7", false)["url"].as_str().unwrap().to_string();
        let r = get(&url, "bytes=2-4");
        assert!(r.starts_with("HTTP/1.1 206") && r.contains("Content-Range: bytes 2-4/10") && r.ends_with("\r\n\r\n234"), "{r}");
        assert!(get(&url, "").ends_with("0123456789") && get(&url, "bytes=-2").ends_with("\r\n\r\n89") && get(&url, "bytes=99-").contains(" 416 "));
        let port = url.split('/').nth(2).unwrap();
        assert!(get(&format!("http://{port}/чужой/a/7"), "").contains(" 404 ") && p.source("8", false)["error"].is_string());
    }
}
