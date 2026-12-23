//! Сколько займёт прогон – по журналу прогонов этой машины (estimate.py) – и счётчик распознанного (totals.py).
use std::collections::BTreeMap;
use std::io::Write;
use std::path::Path;

use serde_json::{json, Value};

use crate::{models, places};

const PRIOR_TEXT: f64 = 84.0 / 420.0; // секунд работы на секунду записи: RNN-T на процессоре
const PRIOR_ROLES: f64 = 81.0 / 420.0;
const AUDIO: f64 = 0.01;

fn lines(p: &Path) -> Vec<Value> {
    std::fs::read_to_string(p).unwrap_or_default().lines().filter_map(|l| serde_json::from_str(l).ok()).collect()
}

pub fn load_runs() -> Vec<Value> {
    lines(&places::runs()).into_iter().filter(|r| r["audio_sec"].as_f64().is_some_and(|v| v > 0.0) && r["text_sec"].is_number()).collect()
}

fn median(mut v: Vec<f64>) -> Option<f64> {
    v.sort_by(f64::total_cmp);
    let n = v.len();
    (n > 0).then(|| (v[(n - 1) / 2] + v[n / 2]) / 2.0)
}

fn tag(run: &Value) -> String {
    match (run["asr"].as_str().unwrap_or(""), run["model"].as_str()) {
        ("whisper", size) => format!("whisper-{}", size.unwrap_or("medium")),
        (asr, _) => asr.into(),
    }
}

/// (секунд, основание: runs – прогоны этой модели, scaled – пересчёт с другой, prior – прикидка).
pub fn estimate(audio: f64, key: &str, device: &str, speakers: bool, clusters: i64, done: f64, runs: &[Value]) -> (f64, &'static str) {
    let rate = |r: &Value| r["text_sec"].as_f64().unwrap() / r["audio_sec"].as_f64().unwrap();
    let here: Vec<&Value> = runs.iter().filter(|r| r["device"] == device).collect();
    let speed = models::speed(key).unwrap_or(1.0);
    let same = median(here.iter().filter(|r| tag(r) == key).map(|r| rate(r)).collect());
    let other = median(here.iter().filter_map(|r| Some(rate(r) / models::speed(&tag(r))?)).collect());
    let (text, mut basis) = match (same, other) {
        (Some(t), _) => (t, "runs"),
        (_, Some(t)) => (t * speed, "scaled"),
        _ => (PRIOR_TEXT * speed, "prior"),
    };
    let mut sec = audio * (AUDIO + text * (1.0 - done));
    if speakers {
        let rows: Vec<&Value> = runs.iter().filter(|r| r["roles_sec"].is_number() && (r["clusters"] == 1) == (clusters == 1)).collect();
        let fresh: Vec<&Value> = rows.iter().copied().filter(|r| r["prosody"] != true).collect();
        let rows = if fresh.is_empty() { rows } else { fresh };
        let roles = median(rows.iter().map(|r| r["roles_sec"].as_f64().unwrap() / r["audio_sec"].as_f64().unwrap()).collect());
        if roles.is_none() {
            basis = "prior";
        }
        sec += audio * roles.unwrap_or(PRIOR_ROLES * if clusters == 1 { 0.05 } else if clusters > 1 { 0.85 } else { 1.0 });
    }
    (sec, basis)
}

pub fn now() -> String {
    chrono::Local::now().format("%Y-%m-%dT%H:%M:%S").to_string()
}

/// Дописать строку журнала; не получилось – не беда: журнал лишь подсказка.
pub fn log(file: &Path, row: &Value) {
    let add = || -> std::io::Result<()> {
        std::fs::create_dir_all(file.parent().unwrap())?;
        writeln!(std::fs::OpenOptions::new().create(true).append(true).open(file)?, "{row}")
    };
    add().ok();
}

pub fn add_total(sec: f64) {
    log(&places::recognized(), &json!({"date": now(), "sec": crate::round(sec, 1)}));
}

/// (когда, секунд записи) по каждой распознанной записи; старые, до появления счётчика, – из журнала прогонов.
pub fn totals(runs: &Path, recognized: &Path) -> Vec<(String, f64)> {
    let read = |p: &Path, key: &str| -> Vec<(String, f64)> {
        lines(p).iter().filter_map(|r| Some((r["date"].as_str()?.into(), r[key].as_f64()?))).filter(|r: &(String, f64)| r.1 > 0.0 && r.0.len() >= 10).collect()
    };
    let rows = read(recognized, "sec");
    let first = rows.iter().map(|r| r.0.clone()).min().unwrap_or("9".into());
    read(runs, "audio_sec").into_iter().filter(|r| r.0 < first).chain(rows).collect()
}

/// {"2026-12-16": секунд записей, распознанных в этот день}.
pub fn by_day() -> Value {
    let mut days = BTreeMap::<String, f64>::new();
    for (when, sec) in totals(&places::runs(), &places::recognized()) {
        *days.entry(when.chars().take(10).collect()).or_default() += sec;
    }
    json!(days)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn past_runs_beat_other_models_and_those_beat_the_guess() {
        let run = |asr: &str, sec: f64, roles: Value| json!({"asr": asr, "device": "cpu", "audio_sec": 100.0, "text_sec": sec, "roles_sec": roles});
        let near = |got: (f64, &'static str), sec: f64, basis: &str| assert!((got.0 - sec).abs() < 1e-9 && got.1 == basis, "{got:?}");
        let mine = [run("gigaam-v4-rnnt-cpp", 10.0, json!(20.0)), run("gigaam-v4-rnnt-cpp", 30.0, Value::Null)];
        near(estimate(100.0, "gigaam-v4-rnnt-cpp", "cpu", true, -1, 0.0, &mine), 1.0 + 20.0 + 20.0, "runs");
        near(estimate(100.0, "gigaam-v4-rnnt-cpp", "cpu", false, -1, 0.5, &mine), 1.0 + 10.0, "runs");
        near(estimate(100.0, "gigaam-v4-rnnt-cpp", "cpu", false, -1, 0.0, &[run("gigaam-v4-rnnt", 10.0, Value::Null)]), 1.0 + 8.8, "scaled");
        assert_eq!(estimate(100.0, "gigaam-v4-rnnt-cpp", "vulkan", false, -1, 0.0, &mine).1, "prior");
    }
}
