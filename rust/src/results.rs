//! Где лежат запись и её результаты:
//! <запись>\<метка модели>\<запись> – text.txt …, служебные – в подпапке data.
//! До 0.4.0 имена были русскими («– текст.txt», «служебные»): такие файлы читаются и дополняются на месте, сами не переименовываются.
use std::path::{Path, PathBuf};

use anyhow::{bail, Result};

use crate::{asr, Segment};

pub const TEXT: &str = ".txt";
pub const SRT: &str = ".srt";
pub const SPEAKERS: &str = ".speakers.txt";
pub const PROSODY: &str = ".prosody.md"; // файлы старых версий: переносят и убирают вместе с записью
pub const PAGE: &str = ".review.html";
pub const REVIEW: &str = ".review.json";
pub const AUTO: &str = ".auto.json";
pub const PARTIAL: &str = ".partial.json";
pub const DRAFT: &str = ".draft.json";
pub const KINDS: [&str; 9] = [SPEAKERS, PROSODY, PAGE, REVIEW, AUTO, PARTIAL, DRAFT, TEXT, SRT];
/// Вид, имя и имя до 0.4.0; двух последних новых не бывает.
const NAMES: [(&str, &str, &str); 5] = [(TEXT, " – text.txt", " – текст.txt"), (SRT, " – subtitles.srt", " – субтитры.srt"),
                                        (SPEAKERS, " – speakers.txt", " – спикеры.txt"),
                                        (PROSODY, " – интонация.md", " – интонация.md"), (PAGE, " – правки.html", " – правки.html")];
const SERVICE: [&str; 4] = [REVIEW, AUTO, PARTIAL, DRAFT];
/// Папка служебных файлов и она же до 0.4.0.
pub const SERVICE_DIRS: [&str; 2] = ["data", "служебные"];
pub const PROGRESS: &str = ".progress.txt";
pub const LIVE_TEXT: &str = ".live.txt";
pub const LIVE_DATA: &str = ".live.json";
pub const WAVE: &str = ".wave.txt";
pub const RECORDING_FILES: [&str; 4] = [PROGRESS, LIVE_TEXT, LIVE_DATA, WAVE];
pub const MEDIA: [&str; 11] = ["mp4", "mkv", "mov", "avi", "webm", "m4a", "mp3", "wav", "ogg", "flac", "aac"];

pub fn stem(p: &Path) -> String {
    p.file_stem().unwrap_or_default().to_string_lossy().into_owned()
}

pub fn name(p: &Path) -> String {
    p.file_name().unwrap_or_default().to_string_lossy().into_owned()
}

/// Расширение с точкой, как suffix в Python; без расширения – пусто.
pub fn ext(p: &Path) -> String {
    p.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default()
}

pub fn is_media(p: &Path) -> bool {
    p.extension().is_some_and(|e| MEDIA.contains(&e.to_string_lossy().to_lowercase().as_str()))
}

/// Метки моделей: GigaAM прежних движков и Whisper – их готовые расшифровки окно тоже показывает.
pub fn is_tag(s: &str) -> bool {
    const KNOWN: [&str; 3] = ["gigaam-v4-rnnt", "gigaam-v4-ctc", "gigaam-ml-v2"];
    let whisper = |s: &str| !s.is_empty() && s.chars().all(|c| c.is_alphanumeric() || c == '_' || c == '-');
    s == asr::TAG || KNOWN.contains(&s) || s.strip_prefix("whisper-").is_some_and(whisper)
}

/// Перевод строки – как у write_text в Python на Windows.
pub fn newlines(text: &str) -> String {
    if cfg!(windows) { text.replace('\n', "\r\n") } else { text.into() }
}

/// Прочитать текст, \r\n -> \n.
pub fn read_text(p: &Path) -> std::io::Result<String> {
    Ok(std::fs::read_to_string(p)?.replace("\r\n", "\n"))
}

/// Файл держит другая программа: занят целиком (32) или занят его кусок (33).
pub fn is_busy(e: &std::io::Error) -> bool {
    cfg!(windows) && matches!(e.raw_os_error(), Some(32 | 33))
}

/// Записать файл результата, создав папки. Подменяется целиком: прерванная запись не оставит от правок человека обрывок.
/// Файл, который другая программа читает, подменить нельзя – он пишется на месте; занятый назван в ошибке по имени.
pub fn write(p: &Path, text: &str) -> anyhow::Result<()> {
    let text = newlines(text);
    let whole = crate::places::write_bytes(p, text.as_bytes());
    let taken = |e: &std::io::Error| is_busy(e) || e.kind() == std::io::ErrorKind::PermissionDenied;
    whole.or_else(|e| if taken(&e) { std::fs::write(p, &text) } else { Err(e) }).map_err(|e| {
        let busy = is_busy(&e);
        let e = anyhow::Error::from(e);
        if busy { e.context(format!("файл «{}» открыт в другой программе", name(p))) } else { e }
    })
}

#[derive(Debug, Clone, PartialEq)]
pub struct Res {
    pub folder: PathBuf,
    pub stem: String,
    pub tag: String,
}

impl Res {
    pub fn of(recording: &Path, tag: &str) -> Self {
        Self { folder: recording.parent().unwrap_or(Path::new("")).into(), stem: stem(recording), tag: tag.into() }
    }

    /// встреча.gigaam-v4-rnnt: заголовок расшифровки.
    pub fn base(&self) -> String {
        format!("{}.{}", self.stem, self.tag)
    }

    pub fn dir(&self) -> PathBuf {
        self.folder.join(&self.tag)
    }

    pub fn path(&self, kind: &str) -> PathBuf {
        match NAMES.iter().find(|n| n.0 == kind) {
            Some(_) => {
                let [new, old] = self.both(kind);
                if !new.exists() && old.exists() { old } else { new }
            }
            None => service_file(&self.dir(), &format!("{}{kind}", self.stem)),
        }
    }

    /// Файл под нынешним именем и под именем до 0.4.0.
    fn both(&self, kind: &str) -> [PathBuf; 2] {
        let (dir, stem) = (self.dir(), &self.stem);
        match NAMES.iter().find(|n| n.0 == kind) {
            Some((_, new, old)) => [new, old].map(|tail| dir.join(format!("{stem}{tail}"))),
            None => SERVICE_DIRS.map(|d| dir.join(d).join(format!("{stem}{kind}"))),
        }
    }
}

/// Служебный файл: где лежит, а нового – в data; есть только прежняя папка – в ней, чтобы не делить файлы на две.
fn service_file(dir: &Path, file: &str) -> PathBuf {
    let [new, old] = SERVICE_DIRS.map(|d| dir.join(d));
    let in_old = !new.join(file).exists() && (old.join(file).exists() || (old.is_dir() && !new.is_dir()));
    if in_old { old } else { new }.join(file)
}

/// Файл самой записи (ход распознавания, текст на ходу).
pub fn recording_file(recording: &Path, kind: &str) -> PathBuf {
    service_file(recording.parent().unwrap_or(Path::new("")), &format!("{}{kind}", stem(recording)))
}

/// Файл результата -> (результат, вид файла); None – лежит не по правилу.
pub fn parse(p: &Path) -> Option<(Res, &'static str)> {
    let (dir, file) = (p.parent()?, name(p));
    let cut = |tail: &str| file.strip_suffix(tail).filter(|s| !s.is_empty()).map(String::from);
    let made = |d: &Path, stem| Some(Res { folder: d.parent()?.into(), stem, tag: name(d) });
    if SERVICE_DIRS.contains(&name(dir).as_str()) && is_tag(&name(dir.parent()?)) {
        return SERVICE.iter().find_map(|k| Some((made(dir.parent()?, cut(k)?)?, *k)));
    }
    if !is_tag(&name(dir)) {
        return None;
    }
    NAMES.iter().find_map(|(k, new, old)| Some((made(dir, cut(new).or_else(|| cut(old))?)?, *k)))
}

/// Результаты всех моделей записи, у которых есть файл вида kind.
pub fn find(folder: &Path, stem: &str, kind: &str) -> Vec<Res> {
    let mut tags: Vec<String> = std::fs::read_dir(folder).into_iter().flatten().flatten()
        .filter(|e| e.path().is_dir()).map(|e| e.file_name().to_string_lossy().into_owned()).filter(|t| is_tag(t)).collect();
    tags.sort();
    tags.into_iter().map(|tag| Res { folder: folder.into(), stem: stem.into(), tag }).filter(|r| r.path(kind).exists()).collect()
}

// ---------------------------------------------------------------- запись в своей папке

pub fn placed(recording: &Path) -> bool {
    recording.parent().is_some_and(|d| name(d).to_lowercase() == stem(recording).to_lowercase())
}

/// b – копия a: размер и время изменения те же.
fn same_copy(a: &Path, b: &Path) -> bool {
    let sig = |p: &Path| { let m = p.metadata().ok()?; Some((m.len(), seconds(m.modified().ok()?) as u64)) };
    matches!((sig(a), sig(b)), (Some(x), Some(y)) if x == y)
}

pub fn seconds(t: std::time::SystemTime) -> f64 {
    t.duration_since(std::time::UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// Где будет лежать запись в своей папке, ничего не создавая.
pub fn home_of(recording: &Path) -> Result<PathBuf> {
    if placed(recording) {
        return Ok(recording.into());
    }
    let (own, dir) = (stem(recording), recording.parent().unwrap_or(Path::new("")));
    for n in 1..1000 {
        let s = if n == 1 { own.clone() } else { format!("{own} ({n})") };
        let d = dir.join(&s);
        let target = d.join(format!("{s}{}", ext(recording)));
        if target.exists() {
            if same_copy(recording, &target) {
                return Ok(target);
            }
            continue;
        }
        let taken = std::fs::read_dir(&d).into_iter().flatten().flatten()
            .any(|e| e.path().is_file() && stem(&e.path()).to_lowercase() == s.to_lowercase());
        if !taken {
            return Ok(renamed_copy(recording).unwrap_or(target));
        }
    }
    bail!("Не нашлось свободного имени папки для {}", name(recording))
}

/// Копия записи в своей папке рядом, переименованная потом в окне.
fn renamed_copy(recording: &Path) -> Option<PathBuf> {
    std::fs::read_dir(recording.parent()?).ok()?.flatten().filter(|e| e.path().is_dir()).find_map(|e| {
        let p = e.path().join(format!("{}{}", e.file_name().to_string_lossy(), ext(recording)));
        (same_copy(recording, &p) && ends(recording).ok()? == ends(&p).ok()?).then_some(p)
    })
}

fn ends(p: &Path) -> std::io::Result<Vec<u8>> {
    use std::io::{Read, Seek, SeekFrom};
    const N: u64 = 1 << 16;
    let mut f = std::fs::File::open(p)?;
    let mut out = vec![];
    (&mut f).take(N).read_to_end(&mut out)?;
    let len = f.metadata()?.len();
    f.seek(SeekFrom::Start(len.saturating_sub(N)))?;
    f.take(N).read_to_end(&mut out)?;
    Ok(out)
}

/// Запись в своей папке: файл из другого места копируется (со временем изменения), сам он остаётся где был.
pub fn place(recording: &Path) -> Result<PathBuf> {
    let target = home_of(recording)?;
    if target == recording || target.exists() {
        return Ok(target);
    }
    std::fs::create_dir_all(target.parent().unwrap())?;
    let tmp = crate::places::with_suffix(&target, ".part");
    let copy = || -> std::io::Result<()> {
        std::fs::copy(recording, &tmp)?;
        #[cfg(not(windows))] // Windows время сохраняет сама, а файл «только для чтения» открыть на запись не даст
        std::fs::OpenOptions::new().write(true).open(&tmp)?.set_modified(recording.metadata()?.modified()?)?;
        std::fs::rename(&tmp, &target)
    };
    if let Err(e) = copy() {
        std::fs::remove_file(&tmp).ok();
        return Err(e.into());
    }
    Ok(target)
}

/// Удалить расшифровку. Всё или ничего: занят один файл – остаются все.
pub fn delete(res: &Res) -> std::io::Result<()> {
    let mut moved: Vec<(PathBuf, PathBuf)> = vec![];
    for p in KINDS.iter().flat_map(|k| res.both(k)).filter(|p| p.exists()) {
        let gone = crate::places::with_suffix(&p, ".del");
        if let Err(e) = std::fs::rename(&p, &gone) {
            for (p, gone) in &moved {
                std::fs::rename(gone, p)?;
            }
            return Err(e);
        }
        moved.push((p, gone));
    }
    for (_, gone) in moved {
        std::fs::remove_file(gone)?;
    }
    for d in SERVICE_DIRS {
        std::fs::remove_dir(res.dir().join(d)).ok(); // не пустая – в ней чужое
    }
    std::fs::remove_dir(res.dir()).ok();
    Ok(())
}

pub fn drop_legacy(res: &Res) {
    for kind in [PROSODY, PAGE] {
        std::fs::remove_file(res.path(kind)).ok();
    }
}

// ---------------------------------------------------------------- имена

/// Знаки, запрещённые в именах файлов Windows.
pub fn bad_chars(s: &str) -> bool {
    s.chars().any(|c| "\\/:*?\"<>|".contains(c) || (c as u32) < 32)
}

/// Имя устройства Windows: CON, COM1, nul.txt…
pub fn reserved(s: &str) -> bool {
    let s = s.split('.').next().unwrap_or("").to_uppercase();
    let numbered = |p: &str| s.strip_prefix(p).is_some_and(|n| n.chars().count() == 1 && "0123456789¹²³".contains(n));
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"].contains(&s.as_str()) || numbered("COM") || numbered("LPT")
}

// ---------------------------------------------------------------- вид файлов

pub fn ts(seconds: f64, srt: bool) -> String {
    let ms = (seconds * 1000.0).round_ties_even() as u64;
    let (h, m, s) = (ms / 3_600_000, ms / 60_000 % 60, ms / 1000 % 60);
    if srt { format!("{h:02}:{m:02}:{s:02},{:03}", ms % 1000) } else { format!("{h:02}:{m:02}:{s:02}") }
}

/// (text.txt, subtitles.srt); mark – пометка «остановлено на…» последней строкой, pos – где.
pub fn text_files(segments: &[Segment], mark: Option<(&str, f64)>) -> (String, String) {
    let mut txt: Vec<String> = segments.iter().map(|s| format!("[{}] {}", ts(s.start, false), s.text)).collect();
    let block = |i: usize, a: f64, b: f64, t: &str| format!("{i}\n{} --> {}\n{t}\n", ts(a, true), ts(b, true));
    let mut srt: Vec<String> = segments.iter().enumerate().map(|(i, s)| block(i + 1, s.start, s.end, &s.text)).collect();
    if let Some((mark, pos)) = mark {
        txt.push(mark.into());
        srt.push(block(srt.len() + 1, pos, pos + 2.0, mark));
    }
    (txt.join("\n") + "\n", srt.join("\n"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn time_and_subtitles_look_like_in_python() {
        assert_eq!((ts(3725.5, false), ts(3725.5, true)), ("01:02:05".into(), "01:02:05,500".into()));
        let s = Segment { start: 0.0, end: 1.25, text: "Да.".into(), words: vec![], src: None };
        let (txt, srt) = text_files(&[s.clone(), s], None);
        assert_eq!(txt, "[00:00:00] Да.\n[00:00:00] Да.\n");
        assert_eq!(srt, "1\n00:00:00,000 --> 00:00:01,250\nДа.\n\n2\n00:00:00,000 --> 00:00:01,250\nДа.\n");
    }

    #[test]
    fn paths_and_back() {
        let r = Res::of(Path::new("a/Встреча/Встреча.m4a"), "whisper-medium");
        for kind in KINDS {
            assert_eq!(parse(&r.path(kind)), Some((r.clone(), kind)));
        }
        assert_eq!(parse(Path::new("a/Встреча/другое/Встреча – text.txt")), None);
        assert_eq!(name(&r.path(SPEAKERS)), "Встреча – speakers.txt");
        assert!(r.path(AUTO).ends_with("whisper-medium/data/Встреча.auto.json"));
        assert!(is_tag("whisper-large-v3") && !is_tag("whisper-") && !is_tag("data"));
    }

    #[test]
    fn a_file_from_elsewhere_gets_its_own_folder_once() {
        let d = crate::testing::folder("place");
        let src = d.join("Встреча.m4a");
        std::fs::write(&src, b"x").unwrap();
        let home = place(&src).unwrap();
        assert_eq!(home, d.join("Встреча").join("Встреча.m4a"));
        assert_eq!(place(&src).unwrap(), home); // та же запись второй раз не копируется
        std::fs::write(&src, b"yy").unwrap();
        assert_eq!(place(&src).unwrap(), d.join("Встреча (2)").join("Встреча (2).m4a"));
        std::fs::rename(d.join("Встреча"), d.join("План")).unwrap();
        std::fs::rename(d.join("План/Встреча.m4a"), d.join("План/План.m4a")).unwrap();
        assert!(reserved("com1.txt") && reserved("NUL") && !reserved("Команда") && bad_chars("а:б"));
    }

    /// Расшифровки до 0.4.0 читаются, дополняются и удаляются под прежними именами.
    #[test]
    fn results_with_russian_names_still_work() {
        let rec = crate::testing::folder("old-names").join("В").join("В.m4a");
        let r = Res::of(&rec, asr::TAG);
        let old = |kind: &str| r.both(kind)[1].clone();
        for kind in [TEXT, SPEAKERS, AUTO] {
            write(&old(kind), "а\n").unwrap();
            assert_eq!((r.path(kind), parse(&old(kind))), (old(kind), Some((r.clone(), kind))));
        }
        assert!(old(TEXT).ends_with("В – текст.txt") && old(AUTO).ends_with("служебные/В.auto.json"));
        assert_eq!(find(rec.parent().unwrap(), "В", SPEAKERS), [r.clone()]);
        assert_eq!(r.path(REVIEW), old(REVIEW)); // правки – рядом с расшифровкой, а не во второй папке
        assert_eq!(recording_file(&rec, WAVE), rec.with_file_name("data").join("В.wave.txt"));
        write(&r.both(AUTO)[0], "б\n").unwrap(); // есть оба – действует новый
        assert_eq!((r.path(AUTO), r.path(REVIEW)), (r.both(AUTO)[0].clone(), r.both(REVIEW)[0].clone()));
        delete(&r).unwrap();
        assert!(!r.dir().exists());
    }

    #[test]
    fn a_result_is_deleted_with_its_folder() {
        let r = Res::of(&crate::testing::folder("delete").join("В").join("В.m4a"), asr::TAG);
        write(&r.path(TEXT), "а\n").unwrap();
        write(&r.path(AUTO), "{}").unwrap();
        delete(&r).unwrap();
        assert!(!r.dir().exists());
    }
}
