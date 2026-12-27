//! Время слов – по вниманию декодера к звуку: у нескольких голов оно идёт по записи вслед за словами.
//!
//! Декодер повторяет готовый текст, по вниманию этих голов строится таблица «жетон – кадр», и по ней ищется самый
//! выгодный путь слева направо (динамическое выравнивание, DTW). Способ и номера голов – из openai-whisper (MIT).
//! Паузу внимание целиком отдаёт одному из соседних слов, поэтому у пауз границы слов – по громкости (to_pauses).
use anyhow::Result;

use super::net::Net;
use super::vocab::{Vocab, END};
use crate::{Word, SR};

const FRAME: f64 = 0.02; // кадр кодировщика, с
const SMOOTH: usize = 7; // кадров в медиане

/// Головы, которые следят за словами: (слой, голова).
fn heads(layers: usize, width: usize) -> Vec<(usize, usize)> {
    match (layers, width) {
        (12, 768) => vec![(5, 3), (5, 9), (8, 0), (8, 4), (8, 7), (8, 8), (9, 0), (9, 7), (9, 9), (10, 5)], // small
        (24, 1024) => vec![(13, 15), (15, 4), (15, 15), (16, 1), (20, 0), (23, 4)], // medium
        (4, 1280) => vec![(2, 4), (2, 11), (3, 3), (3, 6), (3, 11), (3, 14)], // large-v3-turbo
        (32, 1280) => vec![(7, 0), (10, 17), (12, 18), (13, 12), (16, 1), (17, 14), (19, 11), (21, 4), (24, 1), (25, 6)], // large-v3
        _ => { // незнакомый размер: все головы верхней половины
            let all = width / 64;
            (layers / 2..layers).flat_map(|l| (0..all).map(move |h| (l, h))).collect()
        }
    }
}

/// Слова текста со временем от начала окна; frames – кадров кодировщика со звуком; prompt – начало ответа до отметок.
pub fn words(net: &mut Net, vocab: &Vocab, prompt: &[u32], text: &[u32], frames: usize, spaceless: bool) -> Result<Vec<Word>> {
    let groups = split(vocab, text, spaceless);
    if groups.is_empty() || frames == 0 {
        return Ok(vec![]);
    }
    let mut tokens = prompt.to_vec();
    tokens.push(vocab.no_times());
    tokens.extend(text);
    tokens.push(END);
    let looks = net.look(&tokens, &heads(net.sizes.text_layers, net.sizes.text_state), frames)?;
    let table = blend(looks, frames);
    // строка жетона – куда смотрел декодер, когда его выбирал, то есть строка предыдущего
    let table = &table[prompt.len() * frames..(prompt.len() + text.len() + 1) * frames];
    let starts = path(table, frames);
    let mut at = 0;
    Ok(groups.into_iter().map(|(count, text)| {
        let start = starts[at];
        at += count;
        // короткие слова делят один кадр, но слово без длины не досталось бы ни одному говорящему
        Word { start: start as f64 * FRAME, end: starts[at].max(start + 1) as f64 * FRAME, text }
    }).filter(|w| !w.text.trim().is_empty()).collect())
}

/// Жетоны -> слова: (сколько жетонов, текст). Слово начинается с пробела; без пробелов слово – каждый целый знак.
fn split(vocab: &Vocab, tokens: &[u32], spaceless: bool) -> Vec<(usize, String)> {
    let mut out: Vec<(usize, Vec<u8>)> = vec![];
    for &t in tokens {
        let piece = vocab.bytes(t);
        let opens = piece.first() == Some(&b' ') || spaceless && out.last().is_some_and(|w| std::str::from_utf8(&w.1).is_ok());
        match out.last_mut() {
            Some(w) if !opens => {
                w.0 += 1;
                w.1.extend(piece);
            }
            _ => out.push((1, piece.to_vec())),
        }
    }
    out.into_iter().map(|(n, b)| (n, String::from_utf8_lossy(&b).into_owned())).collect()
}

/// Оценки внимания голов [жетон][кадр] -> одна таблица: превратить в доли, уравнять кадры, сгладить и сложить головы.
/// Порядок – как в openai-whisper с 2025 года.
fn blend(looks: Vec<Vec<f32>>, frames: usize) -> Vec<f32> {
    let mut sum = vec![0.0; looks.first().map_or(0, Vec::len)];
    for mut look in looks {
        let rows = (look.len() / frames) as f64;
        for row in look.chunks_exact_mut(frames) {
            let max = row.iter().copied().fold(f32::MIN, f32::max);
            let all: f32 = row.iter_mut().map(|x| { *x = (*x - max).exp(); *x }).sum();
            row.iter_mut().for_each(|x| *x /= all);
        }
        for t in 0..frames {
            let column = || look[t..].iter().step_by(frames).map(|&x| f64::from(x)); // доли бывают такие, что квадрат в f32 – ноль
            let mean = column().sum::<f64>() / rows;
            let spread = (column().map(|x| (x - mean).powi(2)).sum::<f64>() / rows).sqrt();
            let spread = spread.max(mean * 1e-3).max(f64::MIN_POSITIVE); // на кадр все смотрят одинаково – делить не на что
            look[t..].iter_mut().step_by(frames).for_each(|x| *x = ((f64::from(*x) - mean) / spread) as f32);
        }
        look.chunks_exact_mut(frames).for_each(smooth);
        sum.iter_mut().zip(&look).for_each(|(s, x)| *s += x);
    }
    sum
}

/// Медиана по SMOOTH соседям; за краями – отражение.
fn smooth(row: &mut [f32]) {
    let half = SMOOTH / 2;
    if row.len() <= half {
        return;
    }
    let old = row.to_vec();
    let at = |i: isize| {
        let last = old.len() as isize - 1;
        old[(if i < 0 { -i } else if i > last { 2 * last - i } else { i }) as usize]
    };
    for (i, x) in row.iter_mut().enumerate() {
        let mut near: [f32; SMOOTH] = std::array::from_fn(|j| at(i as isize + j as isize - half as isize));
        near.sort_unstable_by(f32::total_cmp);
        *x = near[half];
    }
}

/// Самый тяжёлый путь по таблице [жетон][кадр] слева направо и сверху вниз -> первый кадр каждого жетона.
fn path(table: &[f32], frames: usize) -> Vec<usize> {
    const BOTH: u8 = 0; // следующий жетон на следующем кадре
    const WAIT: u8 = 1; // тот же жетон, следующий кадр
    const NEXT: u8 = 2; // следующий жетон на том же кадре
    let rows = table.len() / frames;
    let mut from = vec![WAIT; table.len()];
    let mut best = vec![f32::NEG_INFINITY; frames + 1]; // best[t + 1] – до кадра t
    best[0] = 0.0;
    for (row, from) in table.chunks_exact(frames).zip(from.chunks_exact_mut(frames)) {
        let mut corner = best[0];
        best[0] = f32::NEG_INFINITY;
        for t in 0..frames {
            let (up, left) = (best[t + 1], best[t]);
            let (score, step) = if corner >= up && corner >= left { (corner, BOTH) } else if left >= up { (left, WAIT) } else { (up, NEXT) };
            best[t + 1] = score + row[t];
            from[t] = step;
            corner = up;
        }
    }
    let mut starts = vec![0; rows];
    let (mut i, mut t) = (rows - 1, frames - 1);
    loop {
        starts[i] = t; // последней сюда попадёт самая ранняя
        match from[i * frames + t] {
            _ if i == 0 && t == 0 => break,
            BOTH if i > 0 && t > 0 => (i, t) = (i - 1, t - 1),
            NEXT if i > 0 => i -= 1,
            _ if t > 0 => t -= 1,
            _ => i -= 1,
        }
    }
    starts
}

const STEP: usize = 160; // 10 мс
const PAUSE: usize = 15; // шагов тишины: короче – ещё не пауза
const LEAST: f64 = 0.1; // короче этого слово у паузы не становится

/// Тихие места от PAUSE шагов: (начало, конец) в секундах. Тихо – ближе к самому тихому, чем к громкому, в этом же звуке.
fn pauses(samples: &[f32]) -> Vec<(f64, f64)> {
    let loud: Vec<f32> = (0..samples.len() / STEP).map(|i| {
        let near = &samples[(i * STEP).saturating_sub(STEP / 2)..((i + 1) * STEP + STEP / 2).min(samples.len())];
        10.0 * (near.iter().map(|x| x * x).sum::<f32>() / near.len() as f32 + 1e-10).log10()
    }).collect();
    let mut sorted = loud.clone();
    sorted.sort_unstable_by(f32::total_cmp);
    let level = |share: usize| sorted.get(sorted.len() * share / 100).copied().unwrap_or(0.0);
    let high = level(95);
    let low = level(10).max(high - 50.0); // выключенный микрофон пишет нули, а шум комнаты – тоже тишина
    if high - low < 10.0 {
        return vec![]; // ровный шум: паузы не отличить
    }
    let edge = low + 0.35 * (high - low);
    let mut at = 0;
    loud.chunk_by(|a, b| (*a < edge) == (*b < edge)).filter_map(|run| {
        let from = at;
        at += run.len();
        (run[0] < edge && run.len() >= PAUSE).then(|| ((from * STEP) as f64 / SR as f64, (at * STEP) as f64 / SR as f64))
    }).collect()
}

/// Подвинуть границы слов к краям пауз: слово кончается там, где стихло, а следующее начинается там, где снова заговорили.
pub fn to_pauses(words: &mut [Word], samples: &[f32]) {
    let pauses = pauses(samples);
    let least = PAUSE as f64 * STEP as f64 / SR as f64;
    // середина самой длинной громкой части: пауза, которая досталась слову целиком, бывает длиннее его самого
    let core = |w: &Word| {
        let mut from = w.start;
        let mut best = (0.0, (w.start + w.end) / 2.0);
        for &(quiet, loud) in pauses.iter().filter(|p| p.1 > w.start && p.0 < w.end).chain([&(w.end, w.end)]) {
            if quiet - from > best.0 {
                best = (quiet - from, (from + quiet) / 2.0);
            }
            from = loud;
        }
        best.1
    };
    let mut middle = 0.0; // середина прошлого слова
    for i in 0..=words.len() {
        let next = words.get(i).map_or(samples.len() as f64 / SR as f64, core);
        // самая длинная пауза между серединами соседних слов
        let part = |p: &(f64, f64)| p.1.min(next) - p.0.max(middle);
        let found = pauses.iter().filter(|p| part(p) > least - 1e-6).max_by(|a, b| part(a).total_cmp(&part(b)));
        if let Some(&(from, to)) = found {
            if let Some(w) = i.checked_sub(1).map(|i| &mut words[i]) {
                w.end = from.max(w.start + LEAST);
            }
            if let Some(w) = words.get_mut(i) {
                w.start = to.min(w.end - LEAST).max(w.start.min(to));
            }
        }
        middle = next;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_path_follows_the_bright_cells() {
        let on = [0, 0, 1, 1, 1, 2, 3, 3]; // какой жетон звучит в кадре
        let table: Vec<f32> = (0..4).flat_map(|i| on.iter().map(move |&o| if o == i { 1.0 } else { 0.0 })).collect();
        assert_eq!(path(&table, on.len()), [0, 2, 5, 6]);
    }

    #[test]
    fn more_tokens_than_frames_still_go_forward() {
        let starts = path(&[0.5; 5 * 2], 2);
        assert!(starts.len() == 5 && starts.is_sorted() && starts[4] <= 1, "{starts:?}");
    }

    #[test]
    fn a_pause_belongs_to_no_word() {
        let mut x = vec![0.0; 3 * SR];
        let mut talk = |from: f64, to: f64| ((from * SR as f64) as usize..(to * SR as f64) as usize).for_each(|i| x[i] = if i % 40 < 20 { 0.3 } else { -0.3 });
        talk(0.5, 1.0);
        talk(2.0, 2.5);
        let word = |start, end| Word { start, end, text: " а".into() };
        // внимание отдало паузу второму слову, а тишину в начале и в конце – крайним
        let mut words = [word(0.0, 0.72), word(0.72, 1.1), word(1.1, 2.9)];
        to_pauses(&mut words, &x);
        let near = |a: f64, b: f64| (a - b).abs() < 0.03;
        assert!(near(words[0].start, 0.5) && words[0].end == 0.72 && words[1].start == 0.72, "{words:?}");
        assert!(near(words[1].end, 1.0) && near(words[2].start, 2.0) && near(words[2].end, 2.5), "{words:?}");
        // пауза длиннее самих слов и досталась одному из них
        let mut words = [word(0.5, 1.95), word(1.95, 2.5)];
        to_pauses(&mut words, &x);
        assert!(near(words[0].start, 0.5) && near(words[0].end, 1.0) && near(words[1].start, 2.0), "{words:?}");
        let mut words = [word(0.5, 1.0), word(1.0, 2.5)];
        to_pauses(&mut words, &x);
        assert!(near(words[0].end, 1.0) && near(words[1].start, 2.0) && near(words[1].end, 2.5), "{words:?}");
        let mut one = [word(0.0, 1.0)];
        to_pauses(&mut one, &[0.1; SR]); // тишины нет – ничего не двигается
        assert_eq!((one[0].start, one[0].end), (0.0, 1.0));
    }

    #[test]
    fn a_single_spike_is_smoothed_away() {
        let mut row = vec![0.0; 20];
        row[10] = 9.0;
        row[0..4].fill(1.0);
        smooth(&mut row);
        assert_eq!((row[10], row[0]), (0.0, 1.0));
    }

    #[test]
    fn a_frame_everyone_looks_at_says_nothing() {
        // первый кадр ярче всех у каждого жетона, а второй и третий кадры – у каждого свои
        let looks = [[9.0, 5.0, 1.0], [9.0, 1.0, 5.0]].concat();
        let table = blend(vec![looks], 3);
        assert!(table[0].abs() < 1e-3 && table[3].abs() < 1e-3, "{table:?}");
        assert!(table[1] > 0.9 && table[2] < -0.9 && table[4] < -0.9 && table[5] > 0.9, "{table:?}");
        // кадр, на который почти не смотрят, не перевешивает остальные
        let table = blend(vec![[[60.0, 0.0], [60.0, 5.0], [60.0, 1.0]].concat()], 2);
        assert!(table.iter().all(|x| x.abs() < 2.0), "{table:?}");
    }

    #[test]
    fn words_open_with_a_space_and_punctuation_stays_with_its_word() {
        let v = Vocab::new([" \u{43f}\u{440}\u{438}", "вет", ",", " мир", "日", "本"].iter().map(|s| s.as_bytes().to_vec()).collect(), 51865);
        assert_eq!(split(&v, &[0, 1, 2, 3], false), [(3, " привет,".to_string()), (1, " мир".to_string())]);
        assert_eq!(split(&v, &[4, 5], true).len(), 2);
    }
}
