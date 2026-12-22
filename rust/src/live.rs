//! Текст на ходу: готовый черновик записи (<запись>.live.json), из которого очередь берёт фразы и имена (live.py).
use std::path::Path;

use serde_json::Value;

use crate::{results, Segment, Src, Word};

/// Подсказка разметке: с, по, имя, имя дал пользователь.
pub type Hint = (f64, f64, String, bool);

pub struct Draft {
    pub phrases: Vec<Segment>,
    pub covered: Vec<(Src, f64, f64)>, // прослушано целиком
    pub hints: Vec<Hint>,
}

const EDGE: f64 = 0.5; // кусок считается прослушанным, даже если текст на ходу начал или кончил чуть позже

pub fn fingerprint(recording: &Path) -> Option<(u64, f64)> {
    let m = recording.metadata().ok()?;
    Some((m.len(), crate::round(results::seconds(m.modified().ok()?), 3)))
}

/// Черновик этой записи; нет файла, другая версия, модель или файл записи, испорчен – None.
pub fn load(recording: &Path) -> Option<Draft> {
    let d: Value = serde_json::from_str(&std::fs::read_to_string(results::recording_file(recording, results::LIVE_DATA)).ok()?).ok()?;
    let media = (d["media"]["size"].as_u64()?, d["media"]["mtime"].as_f64()?);
    let model = ["gigaam-v4-rnnt-cpp", "gigaam-v4-rnnt"].contains(&d["model"].as_str()?);
    if d["version"] != 1 || !model || media != fingerprint(recording)? {
        return None;
    }
    let src = |v: &Value| match v.as_str()? { "mic" => Some(Src::Mic), "sys" => Some(Src::Sys), _ => None };
    let (mut phrases, mut hints) = (vec![], vec![]);
    for p in d["phrases"].as_array()? {
        let words = p["words"].as_array()?.iter().map(|w| Some(Word { start: w["s"].as_f64()?, end: w["e"].as_f64()?, text: w["w"].as_str()?.into() }))
            .collect::<Option<Vec<_>>>()?;
        let s = Segment { start: p["start"].as_f64()?, end: p["end"].as_f64()?, text: p["text"].as_str()?.into(), words, src: Some(src(&p["src"])?) };
        if let Some(n) = p["voice"].as_u64().filter(|&n| n != 0) { // 0 – сам пользователь: его знает и разметка
            let v = &d["voices"][n.to_string()];
            if let Some(name) = v["name"].as_str().filter(|n| !n.is_empty()) {
                hints.push((s.start, s.end, name.into(), v["user"] == true));
            }
        }
        phrases.push(s);
    }
    phrases.sort_by(|a, b| a.start.total_cmp(&b.start));
    let covered = d["covered"].as_array()?.iter().map(|c| Some((src(&c[0])?, c[1].as_f64()?, c[2].as_f64()?))).collect::<Option<Vec<_>>>()?;
    Some(Draft { phrases, covered, hints })
}

impl Draft {
    fn sources(&self) -> impl Iterator<Item = Src> + '_ {
        [Src::Mic, Src::Sys].into_iter().filter(|s| self.covered.iter().any(|c| c.0 == *s))
    }

    /// Каждый источник записи прослушан от lo до hi без перерыва.
    pub fn heard(&self, lo: f64, hi: f64) -> bool {
        self.sources().all(|src| self.covered.iter().any(|c| c.0 == src && c.1 - EDGE <= lo && hi <= c.2 + EDGE))
    }

    /// Какая доля записи уже прослушана.
    pub fn share(&self, duration: f64) -> f64 {
        let heard = |src| self.covered.iter().filter(|c| c.0 == src).map(|c| (c.2.min(duration) - c.1.max(0.0)).max(0.0)).sum::<f64>();
        self.sources().map(heard).reduce(f64::min).map_or(0.0, |s| (s / duration).min(1.0))
    }

    /// Фразы вместо распознавания куска i, если он прослушан: те, чья середина попадает в кусок и половины пауз вокруг.
    pub fn ready(&self, spans: &[(f64, f64)], i: usize) -> Option<Vec<Segment>> {
        let (lo, hi) = spans[i];
        if !self.heard(lo, hi) {
            return None;
        }
        let left = if i > 0 { (spans[i - 1].1 + lo) / 2.0 } else { f64::NEG_INFINITY };
        let right = spans.get(i + 1).map_or(f64::INFINITY, |n| (hi + n.0) / 2.0);
        Some(self.phrases.iter().filter(|p| (left..right).contains(&((p.start + p.end) / 2.0))).cloned().collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_heard_piece_takes_its_phrases() {
        let p = |a, b, t: &str| Segment { start: a, end: b, text: t.into(), words: vec![], src: Some(Src::Mic) };
        let d = Draft { phrases: vec![p(1.0, 2.0, "а"), p(11.0, 12.0, "б")], covered: vec![(Src::Mic, 0.2, 13.0), (Src::Sys, 0.0, 9.0)], hints: vec![] };
        let spans = [(0.0, 9.0), (10.0, 13.0)];
        assert_eq!(d.ready(&spans, 0).unwrap().len(), 1);
        assert!(d.ready(&spans, 1).is_none()); // звук компьютера дальше 9-й секунды не слушали
        assert_eq!(d.share(18.0), 0.5);
    }
}
