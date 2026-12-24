//! Нарезка записи на куски по паузам (Silero VAD) и сборка слов во фразы.
use std::path::Path;

use anyhow::{Context, Result};
use sherpa_onnx::{SileroVadModelConfig, VadModelConfig, VoiceActivityDetector};

use crate::{Segment, Word, SR};

const MAX_CHUNK: f64 = 25.0;
const MIN_CHUNK: f64 = 10.0; // короче кусок режется, только если длинной паузы дальше нет
const PAD: f64 = 0.3;
const WINDOW: usize = 512;

pub type Span = (f64, f64);

/// Где в записи речь: [(начало, конец)] в секундах. tick(доля) – примерно на каждую минуту записи; вернула false –
/// прервать (None).
pub fn speech_spans(samples: &[f32], models: &Path, tick: &mut dyn FnMut(f64) -> bool) -> Result<Option<Vec<Span>>> {
    let model = models.join("vad").join("silero_vad.onnx");
    let cfg = VadModelConfig {
        silero_vad: SileroVadModelConfig {
            model: Some(model.to_string_lossy().into_owned()),
            threshold: 0.5,
            min_silence_duration: 0.3,
            min_speech_duration: 0.1,
            max_speech_duration: 20.0,
            window_size: WINDOW as i32,
            ..Default::default()
        },
        sample_rate: SR as i32,
        num_threads: 1,
        ..Default::default()
    };
    let vad = VoiceActivityDetector::create(&cfg, 60.0).with_context(|| format!("детектор речи: {}", model.display()))?;
    let mut spans = vec![];
    let mut drain = |vad: &VoiceActivityDetector| {
        while let Some(s) = (!vad.is_empty()).then(|| vad.front()).flatten() {
            let start = s.start() as f64;
            spans.push((start / SR as f64, (start + s.n() as f64) / SR as f64));
            drop(s);
            vad.pop();
        }
    };
    for (n, part) in samples.chunks(WINDOW).enumerate() {
        if n % 2000 == 0 && !tick((n * WINDOW) as f64 / samples.len() as f64) {
            return Ok(None);
        }
        vad.accept_waveform(part);
        drain(&vad);
    }
    vad.flush();
    drain(&vad);
    Ok(Some(spans))
}

/// Склеить соседнюю речь в куски до MAX_CHUNK секунд (+ поля PAD, но не дальше середины паузы). Граница – по самой
/// длинной паузе среди тех, что дают кусок от MIN_CHUNK до MAX_CHUNK.
pub fn group(spans: &[Span], total: f64) -> Vec<Span> {
    let mut parts: Vec<Span> = vec![];
    for &(s, e) in spans {
        let n = ((e - s) / MAX_CHUNK).ceil().max(1.0);
        let step = (e - s) / n;
        parts.extend((0..n as usize).map(|k| (s + k as f64 * step, s + (k + 1) as f64 * step)));
    }
    let mut merged: Vec<Span> = vec![];
    let mut i = 0;
    while i < parts.len() {
        let start = parts[i].0;
        let mut last = i;
        while last + 1 < parts.len() && parts[last + 1].1 - start <= MAX_CHUNK {
            last += 1;
        }
        let mut j = last;
        if last != parts.len() - 1 {
            let mut fits: Vec<usize> = (i..=last).filter(|&j| parts[j].1 - start >= MIN_CHUNK).collect();
            if fits.is_empty() {
                fits = (i..=last).collect();
            }
            let pause = |j: usize| parts[j + 1].0 - parts[j].1;
            j = fits.into_iter().max_by(|&a, &b| pause(a).total_cmp(&pause(b)).then(a.cmp(&b))).unwrap();
        }
        merged.push((start, parts[j].1));
        i = j + 1;
    }
    (0..merged.len())
        .map(|i| {
            let (s, e) = merged[i];
            let before = if i > 0 { (merged[i - 1].1 + s) / 2.0 } else { 0.0 };
            let after = if i + 1 < merged.len() { (e + merged[i + 1].0) / 2.0 } else { total };
            ((s - PAD).max(0.0).max(before), (e + PAD).min(total).min(after))
        })
        .collect()
}

/// Слова -> фразы: конец предложения, пауза дольше секунды или фраза длиннее 20 с начинают новую.
pub fn to_segments(words: Vec<Word>) -> Vec<Segment> {
    let mut out = vec![];
    let mut cur: Vec<Word> = vec![];
    let mut flush = |cur: &mut Vec<Word>| {
        if let (Some(a), Some(b)) = (cur.first(), cur.last()) {
            let text: String = cur.iter().map(|w| w.text.as_str()).collect();
            out.push(Segment { start: a.start, end: b.end, text: text.trim().into(), words: std::mem::take(cur), src: None });
        }
    };
    for w in words {
        if !cur.is_empty() && (w.start - cur.last().unwrap().end > 1.0 || w.end - cur[0].start > 20.0) {
            flush(&mut cur);
        }
        let ends = w.text.trim_end().ends_with(['.', '?', '!', '…', '。', '？', '！']);
        cur.push(w);
        if ends {
            flush(&mut cur);
        }
    }
    flush(&mut cur);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pieces_end_on_the_longest_pause() {
        // паузы 0,4 / 2,0 / 0,5 с: граница – на двух секундах
        let got = group(&[(1.0, 8.0), (8.4, 14.0), (16.0, 22.0), (22.5, 30.0)], 31.0);
        assert_eq!(got, [(0.7, 14.3), (15.7, 30.3)]);
        assert_eq!(group(&[(0.1, 60.0)], 60.0).len(), 3); // длиннее 25 с – поровну
        assert!(group(&[], 5.0).is_empty());
        let near = |got: Vec<Span>, want: &[Span]| assert!(got.len() == want.len() && got.iter().zip(want).all(|(a, b)| (a.0 - b.0).abs() < 1e-6 && (a.1 - b.1).abs() < 1e-6), "{got:?}");
        // в короткой паузе граница – посередине, вокруг длинной – поля
        near(group(&[(1.0, 5.0), (6.0, 20.0), (20.2, 30.0), (50.0, 51.0)], 60.0), &[(0.7, 20.1), (20.1, 30.3), (49.7, 51.3)]);
        // пауза 3 с в начале не годится: кусок вышел бы короче 10 с
        near(group(&[(0.0, 2.0), (5.0, 12.0), (12.5, 24.0), (24.3, 30.0)], 30.0)[..1].to_vec(), &[(0.0, 12.25)]);
    }

    #[test]
    fn phrases_end_on_a_full_stop_or_a_pause() {
        let w = |start, end, t: &str| Word { start, end, text: format!(" {t}") };
        let got = to_segments(vec![w(0.0, 0.5, "Да."), w(0.6, 1.0, "Нет"), w(3.0, 3.5, "а"), w(3.6, 4.0, "что?")]);
        assert_eq!(got.iter().map(|s| s.text.as_str()).collect::<Vec<_>>(), ["Да.", "Нет", "а что?"]);
        let long = to_segments((0..30).map(|i| w(i as f64, i as f64 + 0.5, "а")).collect());
        assert!(long.len() == 2 && long.iter().all(|s| s.end - s.start <= 20.0));
    }
}
