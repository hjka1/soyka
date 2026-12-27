//! Поиск ответа: из оценок декодера – самая вероятная последовательность жетонов.
//!
//! Правила отметок времени и перебор – из статьи о Whisper (Radford et al., 2022, раздел 4.5) и описания декодера OpenAI.
use anyhow::Result;

use super::listen::SHORTEST;
use super::net::{Net, Row};
use super::vocab::{Vocab, END};

const FIRST_TIME: u32 = 50; // ответ начинается не позже первой секунды окна

/// Декодер; в тестах – подделка.
pub trait Decoder {
    fn restart(&mut self);
    fn next_cell(&self) -> u32;
    /// Оценки слов после каждого жетона, подряд.
    fn say(&mut self, rows: &[Row]) -> Result<&[f32]>;
}

impl Decoder for Net {
    fn restart(&mut self) {
        Net::restart(self);
    }
    fn next_cell(&self) -> u32 {
        Net::next_cell(self)
    }
    fn say(&mut self, rows: &[Row]) -> Result<&[f32]> {
        Net::say(self, rows)
    }
}

/// Чем закончился поиск.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub enum End {
    #[default]
    Done,
    /// Предел длины: ответ оборван.
    Limit,
    /// Все варианты пошли по кругу.
    Loop,
}

#[derive(Debug, Clone, Default)]
pub struct Found {
    pub tokens: Vec<u32>, // без последнего END
    /// Средний логарифм вероятности жетона.
    pub sure: f32,
    /// Вероятность, что речи в окне нет.
    pub silence: f32,
    pub end: End,
}

#[derive(Clone, Default)]
struct Line {
    tokens: Vec<u32>,
    cells: Vec<u32>, // своё в кеше декодера
    sum: f32,
}

impl Line {
    fn finish(mut self) -> Found {
        if self.tokens.last() == Some(&END) {
            self.tokens.pop();
        }
        Found { sure: self.sum / (self.tokens.len() + 1) as f32, tokens: self.tokens, ..Default::default() }
    }
    /// Чем больше, тем лучше ответ.
    fn score(&self) -> f32 {
        self.sum / self.tokens.iter().filter(|&&t| t != END).count().max(1) as f32
    }
}

pub struct Rules<'a> {
    vocab: &'a Vocab,
    banned: Vec<bool>,
    banned_first: Vec<bool>,
    over: u32, // отметка, с которой звука уже нет
}

impl<'a> Rules<'a> {
    /// width – кадров спектрограммы со звуком.
    pub fn new(vocab: &'a Vocab, width: usize) -> Self {
        let list = |first| {
            let mut out = vec![false; vocab.size];
            vocab.banned(first).for_each(|t| out[t as usize] = true);
            out
        };
        Self { vocab, banned: list(false), banned_first: list(true), over: vocab.zero() + (width.saturating_sub(SHORTEST) / 2) as u32 }
    }

    /// Оценки следующего жетона после said -> логарифмы вероятностей; запрещённое – минус бесконечность.
    fn apply(&self, logits: &mut [f32], said: &[u32]) {
        const NO: f32 = f32::NEG_INFINITY;
        let zero = self.vocab.zero() as usize;
        let banned = if said.is_empty() { &self.banned_first } else { &self.banned };
        logits.iter_mut().zip(banned).filter(|x| *x.1).for_each(|(l, _)| *l = NO);
        let time = |i: usize| said.len().checked_sub(i).and_then(|i| said.get(i)).is_some_and(|&t| self.vocab.is_time(t));
        // отметки идут парами – конец фразы и начало следующей; первая стоит одна
        match (time(1), said.len() < 2 || time(2)) {
            (true, true) => logits[zero..].fill(NO),
            (true, false) => logits[..END as usize].fill(NO),
            _ => {}
        }
        if let Some(&last) = said.iter().rev().find(|&&t| self.vocab.is_time(t)) {
            // время не идёт назад; пустых фраз не бывает: равной может быть только вторая в паре
            let from = last as usize + usize::from(!time(1) || time(2) || said.len() < 2);
            logits[zero..from].fill(NO);
            if last >= self.over && time(1) && said.len() > 1 {
                logits[..END as usize].fill(NO); // звук кончился: дальше модель только сочиняет
                logits[END as usize + 1..].fill(NO);
            }
        }
        if said.is_empty() {
            logits[..zero].fill(NO);
            logits[zero + FIRST_TIME as usize + 1..].fill(NO);
        }
        // вместе отметки вероятнее любого слова – значит, пора ставить отметку
        let best = logits[..zero].iter().copied().fold(NO, f32::max);
        if log_sum(&logits[zero..]) > best {
            logits[..zero].fill(NO);
        }
        let all = log_sum(logits);
        logits.iter_mut().for_each(|l| *l -= all);
    }
}

/// Логарифм суммы экспонент.
fn log_sum(x: &[f32]) -> f32 {
    let max = x.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    if max == f32::NEG_INFINITY {
        return max;
    }
    max + x.iter().filter(|&&v| v > max - 20.0).map(|&v| (v - max).exp()).sum::<f32>().ln()
}

/// n лучших жетонов, лучший первым.
fn best(logits: &[f32], n: usize) -> Vec<(f32, u32)> {
    let mut top: Vec<(f32, u32)> = Vec::with_capacity(n + 1);
    for (i, &l) in logits.iter().enumerate() {
        if l > f32::NEG_INFINITY && (top.len() < n || l > top[n - 1].0) {
            top.insert(top.partition_point(|t| t.0 >= l), (l, i as u32));
            top.truncate(n);
        }
    }
    top
}

/// Последние TAIL жетонов – одно и то же по кругу: сам декодер из этого уже не выходит.
fn loops(tokens: &[u32]) -> bool {
    const TAIL: usize = 48;
    let Some(from) = tokens.len().checked_sub(TAIL) else { return false };
    let tail = &tokens[from..];
    (1..=TAIL / 3).any(|p| tail[p..] == tail[..TAIL - p])
}

/// Свой генератор: одинаковый звук всегда даёт одинаковый текст.
struct Dice(u64);

impl Dice {
    fn roll(&mut self) -> f32 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15); // splitmix64
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        ((z ^ (z >> 31)) >> 40) as f32 / (1u64 << 24) as f32
    }

    /// Случайный жетон; чем выше temperature, тем чаще маловероятные.
    fn draw(&mut self, logits: &[f32], temperature: f32) -> (f32, u32) {
        let max = logits.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let weight = |l: f32| ((l - max) / temperature).exp();
        let mut left = self.roll() * logits.iter().map(|&l| weight(l)).sum::<f32>();
        let mut last = (max, END);
        for (i, &l) in logits.iter().enumerate().filter(|x| *x.1 > f32::NEG_INFINITY) {
            last = (l, i as u32);
            left -= weight(l);
            if left < 0.0 {
                break;
            }
        }
        last
    }
}

pub struct Search<'a> {
    pub rules: &'a Rules<'a>,
    pub width: usize,
    pub longest: usize,
    pub stop: &'a dyn Fn() -> bool,
}

impl Search<'_> {
    /// Ответ на подсказку. temperature 0 – перебор width лучших вариантов, больше – width случайных, лучший из них.
    /// None – попросили остановиться.
    pub fn run(&self, decoder: &mut dyn Decoder, prompt: &[u32], temperature: f32) -> Result<Option<Found>> {
        let size = self.rules.vocab.size;
        decoder.restart();
        let cells: Vec<u32> = (0..prompt.len() as u32).collect();
        let rows: Vec<Row> = prompt.iter().enumerate().map(|(at, &token)| Row { token, at, sees: &cells[..=at] }).collect();
        let logits = decoder.say(&rows)?;
        let start = &logits[..size]; // «речи нет» модель говорит сразу после START
        let silence = (start[self.rules.vocab.silence() as usize] - log_sum(start)).exp();
        let mut first = logits[(prompt.len() - 1) * size..].to_vec();
        self.rules.apply(&mut first, &[]);

        let origin = Line { cells, ..Default::default() };
        let mut dice = Dice(1);
        let (mut live, mut done): (Vec<Line>, Vec<Line>) = (vec![], vec![]);
        let mut stuck = None;
        let grow = |line: &Line, (l, token): (f32, u32)| {
            let mut next = line.clone();
            next.tokens.push(token);
            next.sum += l;
            next
        };
        if temperature > 0.0 {
            live = (0..self.width).map(|_| grow(&origin, dice.draw(&first, temperature))).collect();
        } else {
            live.extend(best(&first, self.width).into_iter().map(|t| grow(&origin, t)));
        }
        while !live.is_empty() && live[0].tokens.len() < self.longest {
            if (self.stop)() {
                return Ok(None);
            }
            let cell = decoder.next_cell();
            live.iter_mut().enumerate().for_each(|(i, l)| l.cells.push(cell + i as u32));
            let rows: Vec<Row> = live.iter().map(|l| Row { token: *l.tokens.last().unwrap(), at: l.cells.len() - 1, sees: &l.cells }).collect();
            let mut logits = decoder.say(&rows)?.to_vec();
            live.iter().zip(logits.chunks_exact_mut(size)).for_each(|(l, row)| self.rules.apply(row, &l.tokens));

            let mut next = vec![];
            if temperature > 0.0 {
                for (line, row) in live.iter().zip(logits.chunks_exact(size)) {
                    let line = grow(line, dice.draw(row, temperature));
                    if line.tokens.last() == Some(&END) { &mut done } else { &mut next }.push(line);
                }
            } else {
                let mut all: Vec<(f32, usize, (f32, u32))> = vec![];
                for (i, row) in logits.chunks_exact(size).enumerate() {
                    all.extend(best(row, self.width + 1).into_iter().map(|t| (live[i].sum + t.0, i, t)));
                }
                all.sort_by(|a, b| b.0.total_cmp(&a.0));
                for (_, i, token) in all {
                    if token.1 == END {
                        done.push(grow(&live[i], token)); // закончивший уступает место следующему
                    } else {
                        next.push(grow(&live[i], token));
                        if next.len() == self.width {
                            break;
                        }
                    }
                }
                if done.len() >= self.width {
                    break;
                }
            }
            // зациклился лучший – остальные варианты обычно тот же круг с одним отличием; зациклился другой – выбывает он один
            let over = temperature == 0.0 && next.first().is_some_and(|l| loops(&l.tokens));
            let (round, rest): (Vec<Line>, Vec<Line>) = next.into_iter().partition(|l| loops(&l.tokens));
            stuck = round.into_iter().next().or(stuck);
            live = if over { vec![] } else { rest };
        }
        let mut end = End::Done;
        if done.len() < self.width {
            done.extend(live); // предел длины: оборванные спорят с теми, кто закончил
        }
        if done.is_empty() {
            (end, done) = (End::Loop, stuck.into_iter().collect());
        }
        let winner = done.into_iter().max_by(|a, b| a.score().total_cmp(&b.score())).unwrap_or_default();
        if end == End::Done && winner.tokens.last() != Some(&END) {
            end = End::Limit;
        }
        Ok(Some(Found { silence, end, ..winner.finish() }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SIZE: usize = 51865;
    const A: u32 = 300;
    const B: u32 = 301;
    const C: u32 = 302;

    /// Декодер с заданными ответами: next(сказанное) -> [(жетон, вероятность)], остальное почти невозможно.
    struct Script<F> {
        next: F,
        cells: Vec<u32>,
        out: Vec<f32>,
    }

    impl<F: Fn(&[u32]) -> Vec<(u32, f32)>> Decoder for Script<F> {
        fn restart(&mut self) {
            self.cells.clear();
        }
        fn next_cell(&self) -> u32 {
            self.cells.len() as u32
        }
        fn say(&mut self, rows: &[Row]) -> Result<&[f32]> {
            self.cells.extend(rows.iter().map(|r| r.token));
            self.out = vec![-30.0; rows.len() * SIZE];
            for (r, out) in rows.iter().zip(self.out.chunks_exact_mut(SIZE)) {
                assert_eq!(r.at + 1, r.sees.len());
                let said: Vec<u32> = r.sees.iter().map(|&c| self.cells[c as usize]).skip(PROMPT.len()).collect();
                (self.next)(&said).iter().for_each(|&(t, p)| out[t as usize] = p.ln());
            }
            Ok(&self.out)
        }
    }

    const PROMPT: [u32; 3] = [START, 50263, 50359];
    use super::super::vocab::START;

    fn time(sec: f32) -> u32 {
        50364 + (sec / 0.02).round() as u32
    }

    fn run(next: impl Fn(&[u32]) -> Vec<(u32, f32)>, temperature: f32, stop: bool) -> Option<Vec<u32>> {
        let vocab = Vocab::new(vec![], SIZE);
        let rules = Rules::new(&vocab, 3000);
        let mut d = Script { next, cells: vec![], out: vec![] };
        let s = Search { rules: &rules, width: 5, longest: 20, stop: &|| stop };
        s.run(&mut d, &PROMPT, temperature).unwrap().map(|f| f.tokens)
    }

    /// Сразу после 0:00 вероятнее B, но дальше оно ведёт в тупик.
    fn trap(said: &[u32]) -> Vec<(u32, f32)> {
        match said {
            [] => vec![(time(0.0), 0.9)],
            [_] => vec![(A, 0.4), (B, 0.6)],
            [_, A] => vec![(C, 0.99)],
            [_, B] => (400..440).map(|t| (t, 0.02)).collect(),
            [_, _, _] => vec![(time(1.0), 0.99)],
            _ => vec![(END, 0.99)],
        }
    }

    #[test]
    fn the_best_whole_answer_wins_over_the_best_first_word() {
        assert_eq!(run(trap, 0.0, false).unwrap(), [time(0.0), A, C, time(1.0)]);
    }

    #[test]
    fn random_tries_repeat_themselves() {
        assert_eq!(run(trap, 1.0, false), run(trap, 1.0, false));
    }

    #[test]
    fn circles_are_cut_short() {
        let vocab = Vocab::new(vec![], SIZE);
        let next = |said: &[u32]| if said.is_empty() { vec![(time(0.0), 0.99)] } else { vec![(A, 0.99)] };
        let mut d = Script { next, cells: vec![], out: vec![] };
        let found = Search { rules: &Rules::new(&vocab, 3000), width: 5, longest: 200, stop: &|| false }.run(&mut d, &PROMPT, 0.0).unwrap().unwrap();
        assert!(found.end == End::Loop && found.tokens.len() < 60, "{}", found.tokens.len());
        assert!(loops(&[1, 2, 3].repeat(20)) && !loops(&[1, 2, 3].repeat(10)) && !loops(&(0..60).collect::<Vec<_>>()));
    }

    #[test]
    fn a_circle_beside_the_best_answer_does_not_stop_it() {
        // после A – круг, после B – длинный ответ, и он вероятнее
        let next = |said: &[u32]| match said {
            [] => vec![(time(0.0), 0.99)],
            [_] => vec![(A, 0.4), (B, 0.6)],
            [_, A, ..] => vec![(A, 0.99)],
            _ if said.len() < 70 => vec![(400 + said.len() as u32, 0.99)],
            _ => vec![(END, 0.99)],
        };
        let vocab = Vocab::new(vec![], SIZE);
        let mut d = Script { next, cells: vec![], out: vec![] };
        let found = Search { rules: &Rules::new(&vocab, 3000), width: 5, longest: 200, stop: &|| false }.run(&mut d, &PROMPT, 0.0).unwrap().unwrap();
        assert_eq!((found.end, found.tokens.len(), found.tokens[1]), (End::Done, 70, B));
    }

    #[test]
    fn a_poor_early_end_does_not_beat_a_long_answer() {
        // закончить сразу можно, но это маловероятно, а длинный ответ упирается в предел
        let next = |said: &[u32]| match said {
            [] => vec![(time(0.0), 0.99)],
            [_] => vec![(A, 0.99)],
            [_, _] => vec![(A, 0.9), (END, 0.05)],
            _ => vec![(A + said.len() as u32, 0.99)],
        };
        let vocab = Vocab::new(vec![], SIZE);
        let mut d = Script { next, cells: vec![], out: vec![] };
        let found = Search { rules: &Rules::new(&vocab, 3000), width: 5, longest: 20, stop: &|| false }.run(&mut d, &PROMPT, 0.0).unwrap().unwrap();
        assert_eq!((found.end, found.tokens.len()), (End::Limit, 20));
    }

    #[test]
    fn stop_is_heard() {
        assert_eq!(run(trap, 0.0, true), None);
    }

    #[test]
    fn an_answer_without_an_end_is_cut() {
        let text = run(|said| if said.is_empty() { vec![(time(0.0), 1.0)] } else { vec![(A, 1.0)] }, 0.0, false).unwrap();
        assert_eq!(text.len(), 20);
    }

    /// Что разрешено после said, если модели всё равно.
    fn allowed(said: &[u32]) -> Vec<u32> {
        let vocab = Vocab::new(vec![], SIZE);
        let mut l = vec![-1000.0; SIZE];
        l[A as usize] = 0.0; // иначе отметки вместе перевесят слова
        l[END as usize] = 0.0;
        l[time(1.0) as usize] = -3.0;
        l[time(2.0) as usize] = -3.0;
        l[time(9.0) as usize] = -3.0;
        l[1] = 0.0; // кавычка
        l[START as usize] = 0.0;
        Rules::new(&vocab, 1200).apply(&mut l, said);
        (0..SIZE as u32).filter(|&i| l[i as usize] > -100.0).collect()
    }

    #[test]
    fn times_come_in_pairs_and_go_forward() {
        assert_eq!(allowed(&[]), [time(1.0)]); // первая – не позже секунды
        assert_eq!(allowed(&[time(0.0)]), [A, END]);
        assert_eq!(allowed(&[time(0.0), A]), [A, END, time(1.0), time(2.0), time(9.0)]);
        assert_eq!(allowed(&[time(0.0), A, time(2.0)]), [END, time(2.0), time(9.0)]); // начало следующей или конец
        assert_eq!(allowed(&[time(0.0), A, time(2.0), time(2.0)]), [A, END]);
        assert_eq!(allowed(&[time(0.0), A, time(2.0), time(2.0), A]), [A, END, time(9.0)]);
        assert_eq!(allowed(&[time(0.0), A, time(12.0)]), [END]); // звука 12 с
    }

    #[test]
    fn times_that_are_likelier_together_beat_a_word() {
        let vocab = Vocab::new(vec![], SIZE);
        let mut l = vec![-1000.0; SIZE];
        l[A as usize] = 0.0;
        (0..10).for_each(|i| l[time(3.0) as usize + i] = -1.0);
        Rules::new(&vocab, 3000).apply(&mut l, &[time(0.0), A]);
        assert!(l[A as usize] == f32::NEG_INFINITY);
        assert!((l[time(3.0) as usize] - (0.1f32).ln()).abs() < 1e-3);
    }
}
