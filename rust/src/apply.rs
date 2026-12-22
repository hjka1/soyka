//! Применить правки (.review.json): пересобрать «– спикеры.txt» и пополнить голоса (apply_review.py).
use std::path::Path;

use anyhow::{Context, Result};
use serde_json::{json, Value};

use crate::{audio, people, places, results, round, speakers, transcript};

const MIN_VOICE_SEC: f64 = 3.0;

/// same – имена, про которые человек подтвердил: тот же. -> голоса, не похожие на сохранённые под тем же именем: тогда
/// не записан ни один, окно спросит, кто это.
pub fn apply(js: &Path, models: &Path, threads: usize, same: &[String], log: &dyn Fn(&str)) -> Result<Vec<Value>> {
    let data: Value = serde_json::from_str(&std::fs::read_to_string(js)?)?;
    let (res, _) = results::parse(js).with_context(|| format!("{} лежит не у своего результата", js.display()))?;
    let turns = transcript::write_speakers(&res, &data)?;
    log(&format!("Пересобраны спикеры, реплик {turns}"));

    let (turns, names) = speakers::import(&data).context("расшифровка испорчена")?;
    let mut todo: Vec<(&str, Vec<(f64, f64)>)> = vec![];
    for (k, name) in names.iter().enumerate().filter(|(_, n)| !n.is_empty() && !speakers::generic(n)) {
        let spans: Vec<_> = turns.iter().filter(|t| t.spk == k).map(|t| (t.start, t.end)).collect();
        if spans.iter().map(|s| s.1 - s.0).sum::<f64>() >= MIN_VOICE_SEC {
            todo.push((name, spans));
        }
    }
    let media = res.folder.join(data["media"].as_str().unwrap_or(""));
    if todo.is_empty() || !media.is_file() {
        log(if todo.is_empty() { "Голоса не пополнены: настоящих имён нет" } else { "Голоса не пополнены: запись не найдена" });
        return Ok(vec![]);
    }
    let samples = audio::read(&media, None, &|| false)?;
    let ext = speakers::extractor(models, threads as i32)?;
    let saved = people::load(&places::voices());
    let (mut got, mut unlike) = (vec![], vec![]);
    for (name, spans) in todo {
        let Some(e) = speakers::span_embedding(&ext, &samples, spans)? else { continue };
        let known = same.iter().any(|s| s == name);
        if let Some(score) = people::similarity(name, &e, &saved).filter(|s| *s < people::SAME_PERSON && !known) {
            unlike.push(json!({"name": name, "score": round(score as f64, 2)}));
        }
        got.push((name, e, known));
    }
    if unlike.is_empty() {
        for (name, e, known) in got {
            log(&format!("Голоса: {name}: {}", people::learn(name, &e, known)));
        }
    }
    Ok(unlike)
}
