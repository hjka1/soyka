//! Какая расшифровка со спикерами действует – автоматическая или правки – и её отпечаток (transcript.py).
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use serde_json::{json, Value};
use sha1::{Digest, Sha1};

use crate::places::{json_line, pretty};
use crate::results::{self, Res, AUTO, DRAFT, REVIEW, SPEAKERS};
use crate::speakers;

fn sha(v: &Value) -> String {
    Sha1::digest(json_line(v)).iter().take(8).map(|b| format!("{b:02x}")).collect()
}

fn times(turn: &Value) -> Vec<Value> {
    turn["words"].as_array().into_iter().flatten().map(|w| json!([w["s"], w["e"]])).collect()
}

fn turns(data: &Value) -> impl Iterator<Item = &Value> {
    data["turns"].as_array().into_iter().flatten()
}

/// Отпечаток слов: распознали заново – другой; имена и текст правок его не меняют.
pub fn signature(data: &Value) -> String {
    sha(&json!(turns(data).flat_map(times).collect::<Vec<_>>()))
}

/// Отметка автоматической версии: время слов и номера говорящих.
fn auto_mark(auto: &Value) -> String {
    sha(&json!(turns(auto).map(|t| json!([t["spk"], times(t)])).collect::<Vec<_>>()))
}

pub fn read(p: &Path) -> Option<Value> {
    let v: Value = serde_json::from_str(&std::fs::read_to_string(p).ok()?).ok()?;
    v["turns"].is_array().then_some(v)
}

/// Действующая расшифровка; None – спикеров у результата нет.
pub fn current(res: &Res) -> Option<Value> {
    let (auto, review) = (read(&res.path(AUTO)), read(&res.path(REVIEW)));
    let modified = |k| res.path(k).metadata().and_then(|m| m.modified()).ok();
    let fresh = |r: &Value| auto.as_ref().is_none_or(|a| match r["auto"].as_str() {
        Some(mark) => mark == auto_mark(a),
        None => modified(REVIEW) >= modified(AUTO), // правки прежних версий – без отметки
    });
    match review {
        Some(mut r) if fresh(&r) => {
            for k in ["saved", "edits", "auto"] { // поля только для вкладки правок
                r.as_object_mut()?.shift_remove(k);
            }
            Some(r)
        }
        _ => auto,
    }
}

/// Сделаны ли сохранённые правки к нынешней автоматической версии: запись могли распознать заново.
pub fn edits_fit(res: &Res) -> bool {
    match (read(&res.path(AUTO)), read(&res.path(REVIEW))) {
        (Some(auto), Some(r)) => r["auto"].as_str().is_none_or(|mark| mark == auto_mark(&auto)),
        _ => true,
    }
}

/// Правки из окна – в файл .review.json, с отметкой автоматической версии, к которой они сделаны.
pub fn edits_body(body: &str, res: &Res) -> Result<String> {
    let mut data: Value = serde_json::from_str(body)?;
    if let Some(auto) = read(&res.path(AUTO)) {
        data["auto"] = json!(auto_mark(&auto));
    }
    Ok(pretty(&data))
}

/// Изменить JSON результата, сохранив время изменения файла: по нему решается, действуют ли правки прежних версий.
pub fn rename_speakers(p: &Path, names: &[(&str, &str)]) -> Result<()> {
    let modified = p.metadata()?.modified()?;
    let mut data: Value = serde_json::from_str(&std::fs::read_to_string(p)?)?;
    for s in data["speakers"].as_array_mut().context("нет списка людей")? {
        if let Some((_, new)) = names.iter().find(|(old, _)| s["name"].as_str().is_some_and(|n| n.trim() == *old)) {
            s["name"] = json!(new);
        }
    }
    let text = if p.to_string_lossy().ends_with(REVIEW) { pretty(&data) } else { json_line(&data) };
    results::write(p, &text)?;
    Ok(std::fs::OpenOptions::new().write(true).open(p)?.set_modified(modified)?)
}

/// «– спикеры.txt» по расшифровке. -> сколько реплик.
pub fn write_speakers(res: &Res, data: &Value) -> Result<usize> {
    let (turns, names) = speakers::import(data).context("расшифровка испорчена")?;
    results::write(&res.path(SPEAKERS), &speakers::render(&turns, &names, data["title"].as_str().unwrap_or("")))?;
    results::drop_legacy(res);
    Ok(turns.len())
}

/// Готовые расшифровки, где говорит name: в папке записей со вложенными и у записей очереди (recordings – их папки).
pub fn with_person(name: &str, recordings: &[PathBuf], home: Option<PathBuf>) -> Vec<Res> {
    let mut files = vec![];
    if let Some(home) = &home {
        walk(home, &mut files);
    }
    for d in recordings.iter().filter(|d| home.as_ref().is_none_or(|h| !d.starts_with(h))) {
        for model in std::fs::read_dir(d).into_iter().flatten().flatten() {
            files.extend(std::fs::read_dir(model.path().join(results::SERVICE_DIR)).into_iter().flatten().flatten().map(|e| e.path()));
        }
    }
    let speaks = |p: &Path| read(p).is_some_and(|d| d["speakers"].as_array().into_iter().flatten().any(|s| s["name"].as_str().is_some_and(|n| n.trim() == name)));
    let mut out: Vec<Res> = vec![];
    for p in files {
        if let Some((res, AUTO | REVIEW)) = results::parse(&p) {
            if !out.contains(&res) && speaks(&p) {
                out.push(res);
            }
        }
    }
    out.sort_by_key(|r| (r.folder.clone(), r.stem.clone(), r.tag.clone()));
    out
}

fn walk(d: &Path, out: &mut Vec<PathBuf>) {
    for e in std::fs::read_dir(d).into_iter().flatten().flatten() {
        match e.file_type() {
            Ok(t) if t.is_dir() => walk(&e.path(), out),
            _ => out.push(e.path()),
        }
    }
}

/// Человек old -> new во всех версиях расшифровки, «– спикеры.txt» пересобирается.
pub fn rename_person(res: &Res, old: &str, new: &str) -> Result<()> {
    for p in [AUTO, REVIEW, DRAFT].iter().map(|k| res.path(k)).filter(|p| p.exists()) {
        rename_speakers(&p, &[(old, new)])?;
    }
    if let Some(data) = current(res) {
        write_speakers(res, &data)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edits_win_until_the_recording_is_recognized_again() {
        let folder = crate::testing::folder("transcript").join("В");
        let res = Res::of(&folder.join("В.m4a"), "gigaam-v4-rnnt");
        let auto = |spk: usize, e: f64| json!({"title": "В", "speakers": [{"name": "Спикер 1"}, {"name": "Вера"}],
            "turns": [{"spk": spk, "words": [{"w": " Да.", "s": 0.5, "e": e, "sure": true}]}]});
        results::write(&res.path(AUTO), &auto(0, 1.0).to_string()).unwrap();
        // отпечатки те же, что считает Python: hashlib.sha1(json.dumps([[0, [[0.5, 1.0]]]]).encode()).hexdigest()[:16]
        assert_eq!((signature(&auto(0, 1.0)), auto_mark(&auto(0, 1.0))), ("05c777b6964b5597".into(), "cda0f517efa03ce3".into()));
        let mut edited = auto(0, 1.0);
        (edited["speakers"][0]["name"], edited["edits"]) = (json!("Анна"), json!(1));
        results::write(&res.path(REVIEW), &edits_body(&edited.to_string(), &res).unwrap()).unwrap();
        let now = current(&res).unwrap();
        assert!(now["speakers"][0]["name"] == "Анна" && now.get("edits").is_none() && now.get("auto").is_none());
        assert_eq!(with_person("Анна", &[folder.clone()], None), [res.clone()]);
        rename_person(&res, "Анна", "Яна").unwrap();
        assert!(results::read_text(&res.path(SPEAKERS)).unwrap().contains("Яна: Да."));
        results::write(&res.path(AUTO), &auto(1, 1.0).to_string()).unwrap(); // спикеров посчитали заново
        assert_eq!(current(&res).unwrap()["speakers"][0]["name"], "Спикер 1");
    }
}
