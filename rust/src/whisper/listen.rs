//! Звук -> слова со временем: окна по 30 с, повторные попытки, если ответ сомнительный, и остаток, который модель пропустила.
use std::io::Write;
use std::path::Path;

use anyhow::{Context, Result};

use super::align;
use super::ggml::Devices;
use super::mel::{Mel, HOP};
use super::model::Model;
use super::net::{Net, Row, FRAMES};
use super::search::{End, Found, Rules, Search};
use super::vocab::{Vocab, START};
use crate::{Word, SR};

const WIDTH: usize = 5; // вариантов ответа
const TRIES: [f32; 6] = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]; // насколько случайны слова с каждой попыткой
const DOUBT: f32 = -1.0; // средний логарифм вероятности: ниже – ответ сомнительный
const LOOP: f32 = 2.4; // во сколько раз сжимается зациклившийся текст
const SILENCE: f32 = 0.6;
pub const SHORTEST: usize = 10; // кадров спектрограммы: 0,1 с
const REST: usize = 100; // остаток после последней фразы короче секунды – тишина
const TAIL: usize = 500; // последние 5 с звука: чаще всего там вздох или шум, и модель сочиняет
const TAIL_DOUBT: f32 = -0.8; // поэтому в хвосте верим только уверенному ответу с первой попытки

pub struct Whisper {
    vocab: Vocab,
    filters: Vec<f32>,
    net: Net,
}

// SAFETY: движок не привязан к потоку, а &mut self не даёт звать его из двух сразу
unsafe impl Send for Whisper {}

pub struct Heard {
    pub lang: String,
    pub words: Vec<Word>, // секунды – от начала звука
}

impl Whisper {
    pub fn load(path: &Path, card: Option<usize>, threads: i32) -> Result<Self> {
        let devices = Devices::new(card, threads)?;
        let mut model = Model::load(path, &devices)?;
        let vocab = Vocab::new(std::mem::take(&mut model.pieces), model.sizes.vocab);
        Ok(Self { vocab, filters: std::mem::take(&mut model.filters), net: Net::new(devices, model)? })
    }

    /// Звук 16 кГц; язык None – определить. Ответ None – попросили остановиться.
    pub fn listen(&mut self, samples: &[f32], lang: Option<&str>, stop: &dyn Fn() -> bool) -> Result<Option<Heard>> {
        let mel = Mel::new(samples, &self.filters, FRAMES);
        let mut ready = None; // с какого кадра начинается окно, которое сеть уже слышала
        let lang = match lang {
            Some(l) => l,
            None => {
                self.net.hear(&mel.window(0, FRAMES))?;
                ready = Some(0);
                self.net.restart();
                self.vocab.best_lang(self.net.say(&[Row { token: START, at: 0, sees: &[0] }])?)
            }
        };
        let prompt = [START, self.vocab.lang(lang).with_context(|| format!("модель не знает языка «{lang}»"))?, self.vocab.transcribe()];
        let mut all = vec![];
        let mut before = String::new(); // что услышано в прошлом окне

        let mut from = 0;
        while from + SHORTEST < mel.frames {
            if stop() {
                return Ok(None);
            }
            if ready != Some(from) {
                self.net.hear(&mel.window(from, FRAMES))?;
            }
            ready = Some(from);
            let left = mel.frames - from;
            let tail = from > 0 && left < TAIL;
            let width = left.min(FRAMES);
            let Some(found) = self.answer(&prompt, width, if tail { &TRIES[..1] } else { &TRIES }, stop)? else { return Ok(None) };
            let (mut text, mut said) = phrases(&self.vocab, &found.tokens, left > FRAMES || found.end == End::Limit);
            let now = self.vocab.text(&text);
            let made_up = || found.end == End::Loop || found.sure < TAIL_DOUBT || squeeze(&now) > LOOP || from_subtitles(&now);
            // в тишине модель, бывает, уверенно повторяет прошлую фразу
            if found.silence > SILENCE && (found.sure < DOUBT || now == before) || tail && made_up() {
                text.clear();
                said = Some(width);
            }
            before = now;
            let at = (from * HOP) as f64 / SR as f64;
            // дальше слушать с отметки – значит, слова этого окна кончаются до неё, иначе перекроются со следующими
            let heard = said.filter(|&s| s >= SHORTEST && (left > FRAMES || left > s + REST)).unwrap_or(width).min(width);
            let words = align::words(&mut self.net, &self.vocab, &prompt, &text, heard / 2, Vocab::spaceless(lang))?;
            // нет отметки в конце – дослушано до конца последнего слова
            let said = said.or_else(|| words.last().map(|w| (w.end * 100.0) as usize)).unwrap_or(width).min(width);
            all.extend(words.into_iter().map(|w| Word { start: w.start + at, end: w.end + at, ..w }));
            from += if left <= FRAMES && left <= said + REST { left } else if said < SHORTEST { REST } else { said };
        }
        align::to_pauses(&mut all, samples);
        Ok(Some(Heard { lang: lang.into(), words: all }))
    }

    /// Ответ на окно, которое сеть слышала последним; tries – температуры попыток, пока ответ сомнительный. Не удалась ни
    /// одна – лучший из сомнительных: с высокой температурой чаще выходит бессмыслица.
    fn answer(&mut self, prompt: &[u32], width: usize, tries: &[f32], stop: &dyn Fn() -> bool) -> Result<Option<Found>> {
        let rules = Rules::new(&self.vocab, width);
        let search = Search { rules: &rules, width: WIDTH, longest: self.net.longest(), stop };
        let mut best: Option<(bool, Found)> = None;
        for &t in tries {
            let Some(found) = search.run(&mut self.net, prompt, t)? else { return Ok(None) };
            // оборванный ответ годится, если есть отметка, с которой продолжить
            let whole = match found.end {
                End::Done => true,
                End::Limit => found.tokens.iter().skip(1).any(|&t| self.vocab.is_time(t)),
                End::Loop => false,
            };
            let sane = whole && squeeze(&self.vocab.text(&found.tokens)) <= LOOP;
            if sane && found.sure >= DOUBT || found.silence > SILENCE && found.sure < DOUBT {
                return Ok(Some(found));
            }
            if best.as_ref().is_none_or(|(s, b)| (sane, found.sure) > (*s, b.sure)) {
                best = Some((sane, found));
            }
        }
        Ok(Some(best.map(|b| b.1).unwrap_or_default()))
    }
}

/// Жетоны ответа -> жетоны текста и до какого кадра окна модель дослушала, если в конце стоит отметка. cut – фраза без
/// конца оборвана (окном или пределом длины), её услышит следующее окно.
fn phrases(vocab: &Vocab, tokens: &[u32], cut: bool) -> (Vec<u32>, Option<usize>) {
    let last = tokens.iter().rposition(|&t| vocab.is_time(t)).unwrap_or(0);
    let closed = tokens.len() == last + 1;
    let end = if cut && !closed && last > 0 { last } else { tokens.len() };
    let text = tokens[..end].iter().copied().filter(|&t| vocab.is_text(t)).collect();
    let frame = |i: usize| (tokens[i] - vocab.zero()) as usize * 2; // отметки – через 0,02 с, кадры – через 0,01
    // отметки стоят парой: конец фразы и начало следующей – дальше слушают с конца, между ними может быть тихая речь
    let pair = last > 1 && vocab.is_time(tokens[last - 1]) && frame(last - 1) >= SHORTEST;
    (text, (last > 0 && (closed || cut)).then(|| frame(last - usize::from(pair))))
}

/// Во сколько раз текст сжимается: зацикленный – сильно.
fn squeeze(text: &str) -> f32 {
    let mut z = flate2::write::ZlibEncoder::new(vec![], flate2::Compression::default());
    let packed = z.write_all(text.as_bytes()).and_then(|()| z.finish()).map_or(0, |v| v.len());
    text.len() as f32 / packed.max(1) as f32
}

/// Строки, которые Whisper выучил по субтитрам к видео и пишет там, где никто не говорит.
fn from_subtitles(text: &str) -> bool {
    const WHOLE: [&str; 5] = ["спасибо", "до новых встреч", "продолжение следует", "thank you", "to be continued"];
    const PART: [&str; 11] = [
        "редактор субтитров", "субтитры сделал", "субтитры создавал", "субтитры подготов", "субтитры подогнал", "спасибо за просмотр",
        "в описании под видео", "thanks for watching", "thank you for watching", "subtitles by", "amaraorg",
    ];
    let clean: String = text.to_lowercase().chars().filter(|c| c.is_alphanumeric() || c.is_whitespace()).collect();
    let clean = clean.split_whitespace().collect::<Vec<_>>().join(" ");
    WHOLE.contains(&clean.as_str()) || PART.iter().any(|p| clean.contains(p))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_loop_squeezes_and_speech_does_not() {
        assert!(squeeze(&"да, да, ".repeat(40)) > LOOP);
        assert!(squeeze("Коллеги, добрый день, начнём со сроков и потом посмотрим таблицу.") < LOOP);
        assert_eq!(squeeze(""), 0.0);
    }

    #[test]
    fn an_answer_is_cut_where_the_sound_or_the_limit_ends() {
        let vocab = Vocab::new(vec![], 51865);
        let t = |sec: f32| vocab.zero() + (sec / 0.02).round() as u32;
        let of = |tokens: &[u32], cut| phrases(&vocab, tokens, cut);
        // закончено раньше звука: остаток слушают ещё раз
        assert_eq!(of(&[t(0.0), 1, 2, t(5.0)], false), (vec![1, 2], Some(500)));
        assert_eq!(of(&[t(0.0), 1, 2], false), (vec![1, 2], None));
        // оборвано: фраза без конца достаётся следующему окну
        assert_eq!(of(&[t(0.0), 1, t(5.0), t(5.0), 2], true), (vec![1], Some(500)));
        assert_eq!(of(&[t(0.0), 1, 2], true), (vec![1, 2], None));
        // между фразами пауза: её тоже слушают
        assert_eq!(of(&[t(0.0), 1, t(5.0), t(7.0), 2], true), (vec![1], Some(500)));
        assert_eq!(of(&[t(0.0), 1, t(5.0), t(7.0)], false), (vec![1], Some(500)));
        assert_eq!(of(&[t(0.0), 1, t(0.08), t(0.5)], false), (vec![1], Some(50))); // с самого начала – то же окно ещё раз
        assert_eq!(of(&[], false), (vec![], None));
    }

    #[test]
    fn lines_from_subtitles_are_known() {
        assert!(from_subtitles(" Редактор субтитров А. Иванов") && from_subtitles(" Спасибо.") && from_subtitles(" Спасибо за просмотр!"));
        assert!(!from_subtitles(" Спасибо, коллеги.") && !from_subtitles(" Ну") && !from_subtitles(" Всем спасибо, до новых встреч, коллеги."));
    }
}
