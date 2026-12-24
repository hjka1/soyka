//! Переименовать запись вместе с её папкой, результатами и именами внутри них (rename.py): всё или ничего.
use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use crate::places::{json_line, pretty, with_suffix};
use crate::results::{self, Res, AUTO, DRAFT, PARTIAL, PROSODY, REVIEW, SPEAKERS};

const MAX_PATH: usize = 259;

/// busy – файл открыт в другой программе: можно закрыть её и повторить.
#[derive(Debug, PartialEq)]
pub struct RenameError {
    pub text: String,
    pub busy: bool,
}

fn no<T>(text: impl Into<String>) -> Result<T, RenameError> {
    Err(RenameError { text: text.into(), busy: false })
}

/// Новое имя без расширения записи: «Планёрка.m4a» -> «Планёрка»; «Планёрка 05.12» – точка не расширение.
pub fn stem_of(recording: &Path, name: &str) -> String {
    let (name, ext) = (name.trim(), results::ext(recording));
    let cut = name.len().checked_sub(ext.len()).filter(|&at| !ext.is_empty() && name.is_char_boundary(at) && name[at..].to_lowercase() == ext.to_lowercase());
    cut.map_or(name, |at| &name[..at]).into()
}

/// Ошибка в новом имени записи или "".
pub fn check(stem: &str) -> String {
    if stem.trim().is_empty() {
        "Имя не может быть пустым".into()
    } else if results::bad_chars(stem) {
        "В имени файла нельзя \\ / : * ? \" < > |".into()
    } else if stem.ends_with(['.', ' ']) {
        "Имя не может кончаться точкой или пробелом".into()
    } else if results::reserved(stem) {
        format!("«{stem}» – имя устройства Windows, файл так назвать нельзя")
    } else if stem.chars().count() > 200 {
        "Слишком длинное имя".into()
    } else {
        String::new()
    }
}

fn same_file(a: &Path, b: &Path) -> bool {
    matches!((a.canonicalize(), b.canonicalize()), (Ok(a), Ok(b)) if a == b)
}

/// Другие записи папки с этим именем без расширения.
fn recordings(folder: &Path, stem: &str, but: &Path) -> Option<String> {
    let mut found: Vec<PathBuf> = std::fs::read_dir(folder).into_iter().flatten().flatten().map(|e| e.path())
        .filter(|p| results::is_media(p) && results::stem(p).to_lowercase() == stem.to_lowercase() && !same_file(p, but)).collect();
    found.sort();
    found.first().map(|p| results::name(p))
}

/// -> новый путь записи. Ошибка – всё осталось как было.
pub fn rename(recording: &Path, new_name: &str) -> Result<PathBuf, RenameError> {
    let stem = stem_of(recording, new_name);
    let bad = check(&stem);
    if !bad.is_empty() {
        return no(bad);
    }
    if !recording.exists() {
        return no(format!("Файл записи не найден: {}", recording.display()));
    }
    let (old_stem, new_file) = (results::stem(recording), format!("{stem}{}", results::ext(recording)));
    if new_file == results::name(recording) {
        return Ok(recording.into());
    }
    let folder = recording.parent().unwrap();
    let own = results::placed(recording); // своя папка – переименуется и она
    let final_dir = if own { folder.with_file_name(&stem) } else { folder.into() };
    let shared = recordings(folder, &old_stem, recording); // рядом запись с тем же именем: чьи результаты – не понять
    if let (true, Some(other)) = (own, &shared) {
        return no(format!("В папке записи есть ещё «{other}»: переименуйте вручную"));
    }
    if let Some(other) = recordings(folder, &stem, recording) {
        return no(format!("Рядом уже есть запись «{other}» с этим именем: результаты у них смешались бы"));
    }
    if own && final_dir.exists() && !same_file(folder, &final_dir) {
        return no(format!("Рядом уже есть папка «{stem}»"));
    }

    let inner = folder.join(&new_file);
    let mut moves = vec![(recording.to_path_buf(), inner.clone())]; // запись первой: её чаще всего держит плеер
    let mut edits: Vec<(PathBuf, String)> = vec![];
    let last = |p: &Path| final_dir.join(p.strip_prefix(folder).unwrap()); // где файл окажется после переименования папки
    if shared.is_none() {
        for kind in results::KINDS {
            for res in results::find(folder, &old_stem, kind) {
                let (src, dst) = (res.path(kind), Res { stem: stem.clone(), ..res.clone() }.path(kind));
                if let Some(text) = fixed(&src, kind, &res, &results::name(recording), &new_file, &stem) {
                    edits.push((last(&dst), text));
                }
                moves.push((src, dst));
            }
        }
        moves.extend(results::RECORDING_FILES.iter().map(|k| (results::recording_file(recording, k), results::recording_file(&inner, k))).filter(|m| m.0.exists()));
    }
    for (src, dst) in &moves {
        if last(dst).to_string_lossy().encode_utf16().count() > MAX_PATH {
            return no(format!("Слишком длинное имя для этой папки: «{}» не поместится в путь Windows", results::name(dst)));
        }
        if dst.exists() && !same_file(src, dst) {
            return no(format!("Рядом уже есть «{}»", results::name(dst)));
        }
    }
    if own && results::name(folder) != stem {
        moves.push((folder.into(), final_dir.clone()));
    }
    act(&moves, &edits)?;
    Ok(final_dir.join(new_file))
}

/// Новое содержимое файла с новым именем записи; None – менять нечего.
fn fixed(p: &Path, kind: &str, res: &Res, old_media: &str, new_media: &str, new_stem: &str) -> Option<String> {
    let text = results::read_text(p).ok()?;
    let new_base = format!("{new_stem}.{}", res.tag);
    if [SPEAKERS, PROSODY].contains(&kind) {
        return text.strip_prefix(&format!("# {}\n", res.base())).map(|rest| format!("# {new_base}\n{rest}"));
    }
    if ![AUTO, REVIEW, DRAFT, PARTIAL].contains(&kind) {
        return None;
    }
    let mut data: Value = serde_json::from_str(&text).ok()?;
    let o = data.as_object_mut()?;
    for (key, old, new) in [("media", old_media, new_media), ("title", &res.base(), &new_base)] {
        if o.get(key).is_some_and(|v| v == old) {
            o.insert(key.into(), json!(new));
        }
    }
    if o.contains_key("stem") {
        o.insert("stem".into(), json!(new_base));
    }
    Some(if kind == REVIEW { pretty(&data) } else { json_line(&data) })
}

fn why(e: &std::io::Error, p: &Path) -> RenameError {
    let name = results::name(p);
    // внутри папки открыт файл – Windows отвечает «нет доступа» (5), а не «занят»
    let folder = p.is_dir() && cfg!(windows) && e.raw_os_error() == Some(5);
    let text = match e.raw_os_error() {
        _ if folder => format!("Папка «{name}» или файл в ней открыты в другой программе. Закройте её и повторите"),
        Some(32 | 33) => format!("«{name}» открыт в другой программе (плеер, редактор). Закройте её и повторите"),
        Some(3 | 206) => format!("Слишком длинное имя для этой папки («{name}»)"),
        _ if e.kind() == std::io::ErrorKind::PermissionDenied => format!("Нет прав менять «{name}» в этой папке"),
        _ => format!("Не удалось переименовать «{name}»: {e}"),
    };
    RenameError { text, busy: folder || matches!(e.raw_os_error(), Some(32 | 33)) }
}

/// Новое содержимое – целиком или никак, время файла прежнее: по нему решается, действуют ли правки.
fn swap(p: &Path, bytes: &[u8], modified: std::time::SystemTime) -> std::io::Result<()> {
    let tmp = with_suffix(p, ".tmp");
    let write = || {
        std::fs::write(&tmp, bytes)?;
        std::fs::OpenOptions::new().write(true).open(&tmp)?.set_modified(modified)?;
        std::fs::rename(&tmp, p)
    };
    write().inspect_err(|_| { std::fs::remove_file(&tmp).ok(); })
}

fn act(moves: &[(PathBuf, PathBuf)], edits: &[(PathBuf, String)]) -> Result<(), RenameError> {
    let (mut done, mut written) = (0, vec![]);
    let mut go = || -> Result<(), RenameError> {
        for (src, dst) in moves {
            std::fs::rename(src, dst).map_err(|e| why(&e, src))?;
            done += 1;
        }
        for (p, text) in edits {
            let (old, modified) = (|| Ok((std::fs::read(p)?, p.metadata()?.modified()?)))().map_err(|e| why(&e, p))?;
            swap(p, results::newlines(text).as_bytes(), modified).map_err(|e| why(&e, p))?;
            written.push((p, old, modified));
        }
        Ok(())
    };
    let Err(e) = go() else { return Ok(()) };
    let mut stuck: Vec<String> = written.iter().filter(|(p, old, modified)| swap(p, old, *modified).is_err()).map(|(p, ..)| results::name(p)).collect();
    stuck.extend(moves[..done].iter().rev().filter(|(src, dst)| std::fs::rename(dst, src).is_err()).map(|(_, dst)| results::name(dst)));
    let end = if stuck.is_empty() { "ничего не переименовано.".into() } else { format!("вернуть как было не удалось: {}", stuck.join(", ")) };
    Err(RenameError { text: format!("{} – {end}", e.text), busy: e.busy })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::results::TEXT;

    fn made(name: &str) -> (PathBuf, Res) {
        let rec = crate::testing::folder(name).join("Старое").join("Старое.m4a");
        let res = Res::of(&rec, "gigaam-v4-rnnt");
        results::write(&rec, "звук").unwrap();
        results::write(&res.path(TEXT), "[00:00:00] Да.\n").unwrap();
        results::write(&res.path(SPEAKERS), "# Старое.gigaam-v4-rnnt\n\nтекст\n").unwrap();
        results::write(&res.path(AUTO), r#"{"media": "Старое.m4a", "title": "Старое.gigaam-v4-rnnt", "stem": "Старое.gigaam-v4-rnnt"}"#).unwrap();
        (rec, res)
    }

    #[test]
    fn folder_results_and_names_inside_follow() {
        let (rec, _) = made("rename");
        let new = rename(&rec, "План 05.12.m4a").unwrap();
        assert_eq!(new, rec.parent().unwrap().with_file_name("План 05.12").join("План 05.12.m4a"));
        let res = Res::of(&new, "gigaam-v4-rnnt");
        assert!(new.exists() && res.path(TEXT).exists() && !rec.parent().unwrap().exists());
        assert_eq!(results::read_text(&res.path(SPEAKERS)).unwrap(), "# План 05.12.gigaam-v4-rnnt\n\nтекст\n");
        assert_eq!(results::read_text(&res.path(AUTO)).unwrap(), r#"{"media": "План 05.12.m4a", "title": "План 05.12.gigaam-v4-rnnt", "stem": "План 05.12.gigaam-v4-rnnt"}"#);
        assert!(rename(&new, "план 05.12").unwrap().exists()); // только регистр букв
    }

    #[test]
    #[cfg(windows)]
    fn a_busy_file_leaves_everything_as_it_was() {
        use std::os::windows::fs::OpenOptionsExt;
        let (rec, res) = made("rename-busy");
        let held = std::fs::OpenOptions::new().read(true).share_mode(1).open(res.path(TEXT)).unwrap();
        let e = rename(&rec, "Новое").unwrap_err();
        assert!(e.busy && e.text.contains("ничего не переименовано"), "{e:?}");
        assert!(rec.exists() && res.path(AUTO).exists() && res.path(SPEAKERS).exists());
        drop(held);
        assert!(rename(&rec, "Новое").is_ok());
    }

    #[test]
    fn bad_and_taken_names_are_refused() {
        let (rec, _) = made("rename-bad");
        std::fs::create_dir(rec.parent().unwrap().with_file_name("Занято")).unwrap();
        for name in ["", "а/б", "конец.", "NUL", "Занято"] {
            assert!(rename(&rec, name).is_err(), "{name}");
        }
        assert_eq!(rename(&rec, "Старое"), Ok(rec));
    }
}
