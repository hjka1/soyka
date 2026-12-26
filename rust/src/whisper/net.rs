//! Сеть Whisper: кодировщик звука и декодер текста (Radford et al., 2022, раздел 2.2).
use anyhow::{bail, Result};

use super::ggml::{self, Devices, Graph, Runner, Shape, Store, Tensor, F16, F32, I32};
use super::model::{Model, Sizes};

pub const FRAMES: usize = 3000; // кадров спектрограммы в окне: 30 с
const LONGEST: usize = 224; // слов-жетонов в ответе: половина контекста, как у OpenAI
const CELLS: usize = 1152; // подсказка и пять вариантов по LONGEST жетонов

struct Linear {
    w: Tensor,
    b: Tensor,
}

struct Attention {
    norm: Linear,
    q: Linear,
    k: Tensor, // без сдвига
    v: Linear,
    out: Linear,
}

struct Layer {
    own: Attention,
    cross: Option<Attention>, // к звуку: только у декодера
    norm: Linear,
    wide: Linear,
    narrow: Linear,
}

impl Linear {
    fn load(m: &Model, name: &str, from: usize, to: usize) -> Result<Self> {
        Ok(Self { w: m.get(&format!("{name}.weight"), &[from, to])?, b: m.get(&format!("{name}.bias"), &[to])? })
    }
    fn norm(m: &Model, name: &str, n: usize) -> Result<Self> {
        Ok(Self { w: m.get(&format!("{name}.weight"), &[n])?, b: m.get(&format!("{name}.bias"), &[n])? })
    }
    fn apply(&self, g: &Graph, x: Tensor) -> Tensor {
        g.add(g.mul_mat(self.w, x), self.b)
    }
    fn normalize(&self, g: &Graph, x: Tensor) -> Tensor {
        g.norm(x, self.w, self.b)
    }
}

impl Attention {
    fn load(m: &Model, name: &str, n: usize) -> Result<Self> {
        let part = |p: &str| Linear::load(m, &format!("{name}.{p}"), n, n);
        Ok(Self { norm: Linear::norm(m, &format!("{name}_ln"), n)?, q: part("query")?, k: m.get(&format!("{name}.key.weight"), &[n, n])?, v: part("value")?, out: part("out")? })
    }
}

impl Layer {
    fn load(m: &Model, side: &str, i: usize, n: usize) -> Result<Self> {
        let name = |p: &str| format!("{side}.blocks.{i}.{p}");
        Ok(Self {
            own: Attention::load(m, &name("attn"), n)?,
            cross: (side == "decoder").then(|| Attention::load(m, &name("cross_attn"), n)).transpose()?,
            norm: Linear::norm(m, &name("mlp_ln"), n)?,
            wide: Linear::load(m, &name("mlp.0"), n, 4 * n)?,
            narrow: Linear::load(m, &name("mlp.2"), 4 * n, n)?,
        })
    }
    /// Последняя часть слоя: расширить, пропустить через GELU, сузить.
    fn think(&self, g: &Graph, x: Tensor) -> Tensor {
        let y = g.gelu(self.wide.apply(g, self.norm.normalize(g, x)));
        g.add(self.narrow.apply(g, y), x)
    }
}

/// Ключи и значения внимания всех слоёв подряд.
struct Cache {
    k: Tensor,
    v: Tensor,
    _store: Store,
}

impl Cache {
    fn new(devices: &Devices, n: usize) -> Result<Self> {
        let half = || Shape { kind: F16, ne: vec![n as i64], matrix: false };
        let (store, t) = Store::new(devices, &[half(), half()], false)?;
        Ok(Self { k: t[0], v: t[1], _store: store })
    }
}

/// Один жетон на входе декодера.
pub struct Row<'a> {
    pub token: u32,
    pub at: usize,
    /// Какие ячейки кеша он видит, свою – тоже.
    pub sees: &'a [u32],
}

pub struct Net {
    conv: [(Tensor, Tensor); 2],
    audio_places: Tensor,
    encoder: Vec<Layer>,
    audio_norm: Linear,
    words: Tensor,
    text_places: Tensor,
    decoder: Vec<Layer>,
    text_norm: Linear,
    heard: Cache,
    said: Cache,
    used: usize, // занятых ячеек said
    logits: Vec<f32>,
    pub sizes: Sizes,
    runner: Runner,
    _model: Model,
    _devices: Devices,
}

impl Net {
    pub fn new(devices: Devices, model: Model) -> Result<Self> {
        let s = model.sizes.clone();
        let (m, n) = (&model, s.text_state);
        let conv = |i: usize, from: usize| Ok::<_, anyhow::Error>((m.get(&format!("encoder.conv{i}.weight"), &[3, from, n])?, m.get(&format!("encoder.conv{i}.bias"), &[1, n])?));
        Ok(Self {
            conv: [conv(1, s.mels)?, conv(2, n)?],
            audio_places: m.get("encoder.positional_embedding", &[n, s.audio_ctx])?,
            encoder: (0..s.audio_layers).map(|i| Layer::load(m, "encoder", i, n)).collect::<Result<_>>()?,
            audio_norm: Linear::norm(m, "encoder.ln_post", n)?,
            words: m.get("decoder.token_embedding.weight", &[n, s.vocab])?,
            text_places: m.get("decoder.positional_embedding", &[n, s.text_ctx])?,
            decoder: (0..s.text_layers).map(|i| Layer::load(m, "decoder", i, n)).collect::<Result<_>>()?,
            text_norm: Linear::norm(m, "decoder.ln", n)?,
            heard: Cache::new(&devices, n * s.audio_ctx * s.text_layers)?,
            said: Cache::new(&devices, n * CELLS * s.text_layers)?,
            used: 0,
            logits: vec![],
            runner: Runner::new(&devices)?,
            sizes: s,
            _model: model,
            _devices: devices,
        })
    }

    /// Окно спектрограммы [mels][FRAMES] -> память о звуке для декодера.
    pub fn hear(&mut self, mel: &[f32]) -> Result<()> {
        let s = &self.sizes;
        let (n, heads, ctx) = (s.audio_state, s.audio_heads, s.audio_ctx);
        let g = &Graph::new()?;
        let input = g.input(F32, &[FRAMES as i64, s.mels as i64]);
        let mut x = input;
        for (i, &(w, b)) in self.conv.iter().enumerate() {
            x = g.gelu(g.add(g.conv(w, x, i as i32 + 1), b)); // вторая свёртка сжимает время вдвое
        }
        x = g.add(g.transpose(x), self.audio_places);
        for l in &self.encoder {
            let y = l.own.norm.normalize(g, x);
            let k = g.cast(g.mul_mat(l.own.k, y), F16);
            let v = g.cast(l.own.v.apply(g, y), F16);
            let part = |t| g.heads(t, 0, n, ctx, heads);
            let y = g.attention(part(l.own.q.apply(g, y)), part(k), part(v), std::ptr::null_mut());
            x = l.think(g, g.add(l.own.out.apply(g, y), x));
        }
        x = self.audio_norm.normalize(g, x);
        for (i, l) in self.decoder.iter().enumerate() {
            let a = l.cross.as_ref().unwrap();
            let home = |t| g.slice(t, i * n * ctx, n * ctx);
            g.store(g.mul_mat(a.k, x), home(self.heard.k));
            g.store(a.v.apply(g, x), home(self.heard.v));
        }
        self.runner.run(g, || ggml::set(input, mel))
    }

    /// Начать новый ответ: кеш сказанного пуст.
    pub fn restart(&mut self) {
        self.used = 0;
    }

    /// Номер ячейки, которую займёт следующий жетон.
    pub fn next_cell(&self) -> u32 {
        self.used as u32
    }

    /// Первые layers слоёв декодера; asks получает номер слоя и его вопросы к звуку.
    fn body(&self, g: &Graph, layers: usize, count: usize, asks: &mut dyn FnMut(usize, Tensor)) -> (Tensor, [Tensor; 3]) {
        let s = &self.sizes;
        let (n, heads, ctx, seen) = (s.text_state, s.text_heads, s.audio_ctx, self.used + count);
        let (tokens, places) = (g.input(I32, &[count as i64]), g.input(I32, &[count as i64]));
        let mask = g.input(F16, &[seen as i64, count as i64]);
        let mut x = g.add(g.rows(self.words, tokens), g.rows(self.text_places, places));
        for (i, l) in self.decoder[..layers].iter().enumerate() {
            let y = l.own.norm.normalize(g, x);
            let first = i * n * CELLS;
            let home = |t| g.slice(t, first + self.used * n, count * n);
            g.store(g.mul_mat(l.own.k, y), home(self.said.k));
            g.store(l.own.v.apply(g, y), home(self.said.v));
            let past = |t| g.heads(t, first, n, seen, heads);
            let y = g.attention(g.heads(l.own.q.apply(g, y), 0, n, count, heads), past(self.said.k), past(self.said.v), mask);
            x = g.add(l.own.out.apply(g, y), x);

            let a = l.cross.as_ref().unwrap();
            let q = a.q.apply(g, a.norm.normalize(g, x));
            asks(i, q);
            let sound = |t| g.heads(t, i * n * ctx, n, ctx, heads);
            let y = g.attention(g.heads(q, 0, n, count, heads), sound(self.heard.k), sound(self.heard.v), std::ptr::null_mut());
            x = l.think(g, g.add(a.out.apply(g, y), x));
        }
        (x, [tokens, places, mask])
    }

    fn fill([tokens, places, mask]: [Tensor; 3], rows: &[Row], seen: usize) {
        const HIDDEN: u16 = 0xFC00; // минус бесконечность в f16
        let mut m = vec![HIDDEN; seen * rows.len()];
        for (r, line) in rows.iter().zip(m.chunks_exact_mut(seen)) {
            r.sees.iter().for_each(|&c| line[c as usize] = 0);
        }
        ggml::set(tokens, &rows.iter().map(|r| r.token as i32).collect::<Vec<_>>());
        ggml::set(places, &rows.iter().map(|r| r.at as i32).collect::<Vec<_>>());
        ggml::set(mask, &m);
    }

    /// Следующие жетоны -> оценки всех слов словаря после каждого, строками по sizes.vocab.
    pub fn say(&mut self, rows: &[Row]) -> Result<&[f32]> {
        if self.used + rows.len() > CELLS {
            bail!("ответ слишком длинный");
        }
        let g = Graph::new()?;
        let (x, inputs) = self.body(&g, self.decoder.len(), rows.len(), &mut |_, _| ());
        let logits = g.mul_mat(self.words, self.text_norm.normalize(&g, x));
        g.output(logits);
        let seen = self.used + rows.len();
        self.runner.run(&g, || Self::fill(inputs, rows, seen))?;
        ggml::get(logits, &mut self.logits);
        self.used = seen;
        Ok(&self.logits)
    }

    /// Куда смотрят головы внимания (слой, голова), пока декодер повторяет tokens: на каждую – [жетон][кадр], до softmax.
    /// Кеш сказанного после этого занят повтором.
    pub fn look(&mut self, tokens: &[u32], heads: &[(usize, usize)], frames: usize) -> Result<Vec<Vec<f32>>> {
        self.restart();
        let (n, all, ctx) = (self.sizes.text_state, self.sizes.text_heads, self.sizes.audio_ctx);
        let layers = heads.iter().map(|h| h.0 + 1).max().unwrap_or(0);
        let g = Graph::new()?;
        let mut found = vec![];
        let (_, inputs) = self.body(&g, layers, tokens.len(), &mut |i, q| {
            for &(_, h) in heads.iter().filter(|x| x.0 == i) {
                let k = g.dense(g.head(self.heard.k, i * n * ctx, n, frames, all, h));
                let t = g.mul_mat(k, g.dense(g.head(q, 0, n, tokens.len(), all, h)));
                g.output(t);
                found.push(t);
            }
        });
        let cells: Vec<u32> = (0..tokens.len() as u32).collect();
        let rows: Vec<Row> = tokens.iter().enumerate().map(|(i, &token)| Row { token, at: i, sees: &cells[..=i] }).collect();
        self.runner.run(&g, || Self::fill(inputs, &rows, tokens.len()))?;
        let scale = 1.0 / ((n / all) as f32).sqrt();
        Ok(found.into_iter().map(|t| {
            let mut out = vec![];
            ggml::get(t, &mut out);
            out.iter_mut().for_each(|x| *x *= scale);
            out
        }).collect())
    }

    pub fn longest(&self) -> usize {
        LONGEST
    }
}
