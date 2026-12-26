//! Спектрограмма, как её видел Whisper при обучении: окна Ханна в 400 отсчётов через каждые 160, mel-фильтры из файла
//! модели, логарифм; всё тише максимума на 80 дБ сглажено.
use std::f32::consts::TAU;

use super::model::BINS;

pub const HOP: usize = 160; // 10 мс
const SIZE: usize = 400;
const STEPS: [usize; 6] = [5, 5, 2, 2, 2, 2]; // множители SIZE

pub struct Mel {
    /// Кадров звука; дальше – тишина.
    pub frames: usize,
    rows: usize,
    total: usize,
    data: Vec<f32>, // [rows][total]
}

type C = (f32, f32);

/// Быстрое преобразование Фурье: x берётся через step, out – x.len() / step чисел.
fn fft(x: &[f32], step: usize, factors: &[usize], turn: &[C], out: &mut [C]) {
    let Some((&r, rest)) = factors.split_first() else {
        out[0] = (x[0], 0.0);
        return;
    };
    let part = out.len() / r;
    for (i, half) in out.chunks_exact_mut(part).enumerate() {
        fft(&x[i * step..], step * r, rest, turn, half);
    }
    let mut old = [(0.0, 0.0); 5];
    for k in 0..part {
        (0..r).for_each(|i| old[i] = out[k + i * part]);
        for j in 0..r {
            let at = k + j * part;
            out[at] = (0..r).fold((0.0, 0.0), |s, i| {
                let (w, o) = (turn[at * i * step % SIZE], old[i]);
                (s.0 + o.0 * w.0 - o.1 * w.1, s.1 + o.0 * w.1 + o.1 * w.0)
            });
        }
    }
}

impl Mel {
    /// filters – [rows][BINS]; тишины после звука – не меньше after кадров.
    pub fn new(samples: &[f32], filters: &[f32], after: usize) -> Self {
        let rows = filters.len() / BINS;
        let frames = samples.len() / HOP;
        let total = frames + after;
        let turn: Vec<C> = (0..SIZE).map(|i| (i as f32 * TAU / SIZE as f32).sin_cos()).map(|(s, c)| (c, -s)).collect();
        let hann: Vec<f32> = turn.iter().map(|w| 0.5 - 0.5 * w.0).collect();
        // у фильтра отличны от нуля несколько частот подряд
        let spans: Vec<(usize, &[f32])> = filters.chunks_exact(BINS).map(|f| {
            let from = f.iter().position(|&x| x != 0.0).unwrap_or(0);
            let to = f.iter().rposition(|&x| x != 0.0).map_or(from, |i| i + 1);
            (from, &f[from..to])
        }).collect();
        // до начала записи – её отражение, после конца – тишина
        let at = |i: isize| samples.get(i.unsigned_abs()).copied().unwrap_or(0.0);
        let loud = (samples.len() + SIZE / 2).div_ceil(HOP).min(total); // дальше в окно не попадает ни отсчёта
        let mut data = vec![-10.0f32; rows * total];
        let (mut x, mut spectrum) = (vec![0.0; SIZE], vec![(0.0, 0.0); SIZE]);
        for t in 0..loud {
            let first = (t * HOP) as isize - (SIZE / 2) as isize;
            x.iter_mut().zip(&hann).enumerate().for_each(|(i, (x, w))| *x = at(first + i as isize) * w);
            fft(&x, 1, &STEPS, &turn, &mut spectrum);
            let power: Vec<f32> = spectrum[..BINS].iter().map(|c| c.0 * c.0 + c.1 * c.1).collect();
            for (row, (from, f)) in spans.iter().enumerate() {
                let sum: f32 = f.iter().zip(&power[*from..]).map(|(a, b)| a * b).sum();
                data[row * total + t] = sum.max(1e-10).log10();
            }
        }
        let floor = data.iter().copied().fold(f32::MIN, f32::max) - 8.0;
        data.iter_mut().for_each(|x| *x = (x.max(floor) + 4.0) / 4.0);
        Self { frames, rows, total, data }
    }

    /// width кадров, начиная с from; что за краем – тишина.
    pub fn window(&self, from: usize, width: usize) -> Vec<f32> {
        let mut out = Vec::with_capacity(self.rows * width);
        for row in self.data.chunks_exact(self.total) {
            let part = &row[from.min(self.total)..(from + width).min(self.total)];
            out.extend_from_slice(part);
            out.extend(std::iter::repeat_n(row[self.total - 1], width - part.len()));
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::SR;

    #[test]
    fn fft_is_the_plain_sum() {
        let x: Vec<f32> = (0..SIZE).map(|i| ((i * i) as f32 * 0.37).sin()).collect();
        let turn: Vec<C> = (0..SIZE).map(|i| (i as f32 * TAU / SIZE as f32).sin_cos()).map(|(s, c)| (c, -s)).collect();
        let mut fast = vec![(0.0, 0.0); SIZE];
        fft(&x, 1, &STEPS, &turn, &mut fast);
        for (k, got) in fast.iter().enumerate() {
            let want = x.iter().enumerate().fold((0.0, 0.0), |s, (i, v)| (s.0 + v * turn[i * k % SIZE].0, s.1 + v * turn[i * k % SIZE].1));
            assert!((got.0 - want.0).abs() < 1e-2 && (got.1 - want.1).abs() < 1e-2, "{k}: {got:?} {want:?}");
        }
    }

    #[test]
    fn a_tone_lights_its_own_row_and_silence_follows() {
        let filters: Vec<f32> = (0..4 * BINS).map(|i| if i % BINS / 50 == i / BINS { 1.0 } else { 0.0 }).collect(); // по 50 частот
        let tone: Vec<f32> = (0..SR).map(|i| (i as f32 * TAU * 3000.0 / SR as f32).sin()).collect(); // 75-я частота
        let mel = Mel::new(&tone, &filters, 50);
        assert_eq!(mel.frames, 100);
        let w = mel.window(40, 300);
        assert_eq!(w.len(), 4 * 300);
        assert!(w[300] > w[0] && w[300] > w[600]);
        assert!(w[300 + 80] < w[300] && w[300 + 299] == w[300 + 80]);
    }
}
