//! Люди: сохранённые голоса voices\<Имя>.npy (матрица образцов), правило имени, пополнение голоса (people.py).
use std::path::{Path, PathBuf};

use anyhow::{bail, Result};
use serde_json::{json, Value};

use crate::{places, results};

/// Имя -> образцы голоса.
pub type Voices = Vec<(String, Vec<Vec<f32>>)>;

pub const SAME_PERSON: f32 = 0.55; // ниже – другой человек или ошибка: образец не записывать
const REPEAT: f32 = 0.98; // выше – тот же образец ещё раз
const KEEP: usize = 8; // образцов на человека, старые вытесняются

/// Матрица из .npy: float32 или float64, по строкам. Одномерный массив – одна строка.
pub fn npy(bytes: &[u8]) -> Result<Vec<Vec<f32>>> {
    if bytes.len() < 12 || &bytes[..6] != b"\x93NUMPY" {
        bail!("не .npy");
    }
    let (at, len) = match bytes[6] {
        1 => (10, u16::from_le_bytes([bytes[8], bytes[9]]) as usize),
        _ => (12, u32::from_le_bytes(bytes[8..12].try_into()?) as usize),
    };
    let Some(head) = bytes.get(at..at + len) else { bail!("заголовок обрезан") };
    let head = String::from_utf8_lossy(head);
    if head.contains("'fortran_order': True") {
        bail!("порядок по столбцам не поддерживается");
    }
    let body = &bytes[at + len..];
    let flat: Vec<f32> = if head.contains("<f4") {
        body.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
    } else if head.contains("<f8") {
        body.chunks_exact(8).map(|b| f64::from_le_bytes(b.try_into().unwrap()) as f32).collect()
    } else {
        bail!("тип чисел не поддерживается");
    };
    let shape = head.split("'shape': (").nth(1).and_then(|s| s.split(')').next()).unwrap_or("");
    let dims: Vec<usize> = shape.split(',').filter_map(|s| s.trim().parse().ok()).collect();
    let width = *dims.last().unwrap_or(&0);
    if width == 0 || flat.len() != dims.iter().product::<usize>() {
        bail!("размер не сходится");
    }
    Ok(flat.chunks(width).map(<[f32]>::to_vec).collect())
}

/// Матрица -> .npy (float32), байт в байт как np.save.
pub fn to_npy(rows: &[Vec<f32>]) -> Vec<u8> {
    let dict = format!("{{'descr': '<f4', 'fortran_order': False, 'shape': ({}, {}), }}", rows.len(), rows.first().map_or(0, Vec::len));
    let head = format!("{dict:<width$}\n", width = (10 + dict.len() + 1).div_ceil(64) * 64 - 11);
    let mut out = b"\x93NUMPY\x01\x00".to_vec();
    out.extend((head.len() as u16).to_le_bytes());
    out.extend(head.as_bytes());
    out.extend(rows.iter().flatten().flat_map(|v| v.to_le_bytes()));
    out
}

/// Все голоса папки по алфавиту; испорченный файл пропускается: остальные нужнее.
pub fn load(dir: &Path) -> Voices {
    files(dir).iter().filter_map(|p| Some((results::stem(p), read(p).ok()?))).collect()
}

fn files(dir: &Path) -> Vec<PathBuf> {
    let mut files: Vec<_> = std::fs::read_dir(dir).into_iter().flatten().flatten().map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|e| e == "npy")).collect();
    files.sort();
    files
}

fn read(p: &Path) -> Result<Vec<Vec<f32>>> {
    npy(&std::fs::read(p)?)
}

pub fn same_name(a: &str, b: &str) -> bool {
    a.to_lowercase() == b.to_lowercase()
}

/// Ошибка в имени человека или "".
pub fn name_error(name: &str) -> String {
    if name.trim().is_empty() {
        "Имя не может быть пустым".into()
    } else if results::bad_chars(name) {
        "В имени нельзя \\ / : * ? \" < > |".into()
    } else if results::reserved(name) {
        format!("«{name}» – имя устройства Windows, так назвать нельзя")
    } else if name.chars().count() > 200 {
        "Слишком длинное имя".into()
    } else {
        String::new()
    }
}

/// Файл голоса; None – имя с запрещёнными знаками («..\чужое»).
fn file(name: &str) -> Option<PathBuf> {
    (!results::bad_chars(name) && !name.is_empty()).then(|| places::voices().join(format!("{name}.npy")))
}

pub fn has(name: &str) -> bool {
    file(name).is_some_and(|p| p.exists())
}

/// Люди для окна; «Я» – первым, даже пока его голоса нет.
pub fn rows(me: &str) -> Value {
    // и те, чей файл не читается (образцов 0): иначе такой голос не удалить
    let mut saved: Vec<(String, usize)> = files(&places::voices()).iter().map(|p| (results::stem(p), read(p).map_or(0, |v| v.len()))).collect();
    saved.sort_by_key(|s| s.0.to_lowercase());
    let mine = saved.iter().find(|s| same_name(&s.0, me)).map_or(0, |s| s.1);
    let mut out: Vec<Value> = saved.iter().filter(|s| !same_name(&s.0, me)).map(|(n, k)| json!({"name": n, "n": k, "me": false})).collect();
    if !me.is_empty() {
        out.insert(0, json!({"name": me, "n": mine, "me": true}));
    }
    json!(out)
}

pub fn delete(name: &str) -> bool {
    file(name).is_some_and(|p| std::fs::remove_file(p).is_ok())
}

/// Голос – под новым именем; не было голоса – ничего. Err(None) – под новым именем уже другой голос.
pub fn rename(old: &str, new: &str) -> Result<(), Option<std::io::Error>> {
    let (Some(src), Some(dst)) = (file(old), file(new)) else { return Ok(()) };
    if !src.exists() {
        return Ok(());
    }
    if dst.exists() && !same_name(old, new) {
        return Err(None);
    }
    std::fs::rename(src, dst).map_err(Some)
}

pub fn dot(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

/// Лучшее сходство образца с голосом name; None – голоса нет.
pub fn similarity(name: &str, e: &[f32], saved: &Voices) -> Option<f32> {
    let rows = &saved.iter().find(|v| same_name(&v.0, name))?.1;
    Some(rows.iter().map(|r| dot(r, e)).fold(f32::MIN, f32::max))
}

/// Пополнить голос образцом; trust – человек подтвердил, что это тот же. -> что сказать; Err – почему не записан, хотя должен был.
pub fn learn(name: &str, e: &[f32], trust: bool) -> Result<String, String> {
    let error = name_error(name);
    let Some(p) = file(name).filter(|_| error.is_empty()) else { return Err(format!("голос не записан: {error}")) };
    let score = similarity(name, e, &load(&places::voices()));
    match score {
        Some(s) if s < SAME_PERSON && !trust => return Ok(format!(
            "не похож на сохранённый (сходство {s:.2}), не записан. Другой человек с тем же именем? Удалите его голос в «Людях», если голос устарел")),
        Some(s) if s > REPEAT => return Ok("такой образец уже есть".into()),
        _ => {}
    }
    // голос не читается – не писать поверх: пропали бы прежние образцы
    let mut rows = match if p.exists() { read(&p) } else { Ok(vec![]) } {
        Ok(rows) => rows,
        Err(why) => return Err(format!("голос не записан: сохранённый файл не читается ({why}). Удалите этот голос в «Людях», и он начнётся заново")),
    };
    rows.push(e.to_vec());
    rows.drain(..rows.len().saturating_sub(KEEP));
    match (places::write_bytes(&p, &to_npy(&rows)), score) {
        (Err(e), _) => Err(format!("голос не записан: {e}")),
        (_, None) => Ok("новый голос".into()),
        (_, Some(s)) => Ok(format!("добавлен образец (сходство {s:.2}), образцов {}", rows.len())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn npy_there_and_back_and_a_cut_file_is_rejected() {
        let rows = vec![vec![1.0, 2.0], vec![3.0, 4.0]];
        let b = to_npy(&rows);
        assert_eq!((b.len(), npy(&b).unwrap()), (128 + 16, rows));
        assert!(npy(&b[..b.len() - 4]).is_err() && npy(b"").is_err());
    }

    #[test]
    fn names() {
        assert!(name_error("Анна К.").is_empty() && !name_error("а/б").is_empty() && !name_error("nul").is_empty() && !name_error(" ").is_empty());
        let saved = vec![("Анна".to_string(), vec![vec![1.0, 0.0], vec![0.0, 1.0]])];
        assert_eq!((similarity("анна", &[0.6, 0.8], &saved), similarity("Вера", &[1.0, 0.0], &saved)), (Some(0.8), None));
    }
}
