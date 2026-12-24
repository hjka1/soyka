//! Применить правки (.review.json): пересобрать «– спикеры.txt» и пополнить голоса (apply_review.py).
use std::path::Path;

use anyhow::{bail, Context, Result};
use serde_json::{json, Value};

use crate::tools::Tools;
use crate::{models, people, places, results, round, speakers, transcript};

const MIN_VOICE_SEC: f64 = 3.0;

#[derive(Debug, Default)]
pub struct Applied {
    /// Голоса, не похожие на сохранённые под тем же именем: тогда не записан ни один, окно спросит, кто это.
    pub unlike: Vec<Value>,
    /// Почему голоса не пополнены, хотя должны были ("" – всё в порядке). Сами правки при этом применены.
    pub trouble: String,
}

/// same – имена, про которые человек подтвердил: тот же.
pub fn apply(js: &Path, dir: &Path, threads: usize, same: &[String], tools: &dyn Tools, log: &dyn Fn(&str)) -> Result<Applied> {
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
        return Ok(Applied::default());
    }
    // правки уже в файлах: без голосов – не повод говорить, что они не применились
    Ok(learn(todo, &media, dir, threads, same, tools, log).map_or_else(|e| Applied { trouble: format!("Голоса не пополнены: {e:#}"), ..Default::default() }, |a| a))
}

fn learn(todo: Vec<(&str, Vec<(f64, f64)>)>, media: &Path, dir: &Path, threads: usize, same: &[String], tools: &dyn Tools, log: &dyn Fn(&str)) -> Result<Applied> {
    if !models::downloaded(models::ROLES, dir) {
        bail!("не скачаны модели разметки голоса (Настройки → Модели)");
    }
    let samples = tools.sound(media, &|| false)?;
    let (names, spans): (Vec<&str>, Vec<_>) = todo.into_iter().unzip();
    let prints = tools.prints(&samples, &spans, dir, threads)?;
    let saved = people::load(&places::voices());
    let (mut got, mut unlike) = (vec![], vec![]);
    for (name, e) in names.into_iter().zip(prints) {
        let Some(e) = e else { continue };
        let known = same.iter().any(|s| s == name);
        if let Some(score) = people::similarity(name, &e, &saved).filter(|s| *s < people::SAME_PERSON && !known) {
            unlike.push(json!({"name": name, "score": round(score as f64, 2)}));
        }
        got.push((name, e, known));
    }
    let mut failed = vec![];
    if unlike.is_empty() {
        for (name, e, known) in got {
            match people::learn(name, &e, known) {
                Ok(text) => log(&format!("Голоса: {name}: {text}")),
                Err(why) => failed.push(format!("{name}: {why}")),
            }
        }
    }
    Ok(Applied { unlike, trouble: failed.join(". ") })
}
