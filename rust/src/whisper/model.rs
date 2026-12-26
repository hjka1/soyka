//! Файл модели ggml: размеры, фильтры спектрограммы, словарь и веса.
//!
//! Подряд, числа по 4 байта: метка, 11 размеров, фильтры (строк, столбцов, числа), словарь (сколько, у каждого – длина и
//! байты), потом веса до конца файла: измерений, длина имени, вид чисел, размеры, имя, данные.
use std::collections::HashMap;
use std::fs::File;
use std::io::{BufReader, Read, Seek};
use std::path::Path;

use anyhow::{anyhow, bail, Error, Result};

use super::ggml::{self, Devices, Shape, Store, Tensor};
use super::sys;

const MAGIC: u32 = 0x6767_6d6c;
pub const BINS: usize = 201; // частот у окна в 400 отсчётов

#[derive(Debug, Clone, Default)]
pub struct Sizes {
    pub vocab: usize,
    pub audio_ctx: usize,
    pub audio_state: usize,
    pub audio_heads: usize,
    pub audio_layers: usize,
    pub text_ctx: usize,
    pub text_state: usize,
    pub text_heads: usize,
    pub text_layers: usize,
    pub mels: usize,
}

pub struct Model {
    pub sizes: Sizes,
    pub filters: Vec<f32>, // [mels][BINS]
    pub pieces: Vec<Vec<u8>>,
    weights: HashMap<String, Tensor>,
    _store: Store,
}

fn broken() -> Error {
    anyhow!("файл модели повреждён, скачайте её заново")
}

struct Source(BufReader<File>);

impl Source {
    fn bytes(&mut self, n: usize) -> Result<Vec<u8>> {
        let mut out = vec![];
        let got = self.0.by_ref().take(n as u64).read_to_end(&mut out)?;
        if got == n { Ok(out) } else { Err(broken()) }
    }
    fn u32(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.bytes(4)?.try_into().unwrap()))
    }
    fn size(&mut self) -> Result<usize> {
        self.u32().map(|n| n as usize)
    }
}

struct Entry {
    name: String,
    shape: Shape,
    at: u64,
    bytes: usize,
}

fn entry(f: &mut Source, len: u64) -> Result<Entry> {
    let (dims, name, kind) = (f.size()?, f.size()?, f.u32()?);
    if !(1..=4).contains(&dims) || name > 256 || kind >= sys::TYPE_COUNT as u32 {
        return Err(broken());
    }
    let ne = (0..dims).map(|_| f.u32().map(i64::from)).collect::<Result<Vec<_>>>()?;
    let name = String::from_utf8(f.bytes(name)?).map_err(|_| broken())?;
    let kind = kind as ggml::Kind;
    // SAFETY: вид чисел проверен; у снятых с поддержки видов размер блока – 0
    let (block, size) = unsafe { (sys::ggml_blck_size(kind) as u64, sys::ggml_type_size(kind) as u64) };
    let count = ne.iter().try_fold(1u64, |n, &d| n.checked_mul(d as u64)).ok_or_else(broken)?;
    if block == 0 || count == 0 || ne[0] as u64 % block != 0 {
        return Err(broken());
    }
    let at = f.0.stream_position()?;
    let bytes = (count / block).checked_mul(size).filter(|&b| b <= len - at.min(len)).ok_or_else(broken)?;
    f.0.seek_relative(bytes as i64)?;
    // таблица слов – и таблица, и матрица: из быстрой раскладки строку не достать
    let matrix = dims == 2 && name.contains(".blocks.") && name.ends_with(".weight");
    Ok(Entry { name, shape: Shape { kind, ne, matrix }, at, bytes: bytes as usize })
}

impl Model {
    pub fn load(path: &Path, devices: &Devices) -> Result<Self> {
        let file = File::open(path)?;
        let len = file.metadata()?.len();
        let mut f = Source(BufReader::with_capacity(1 << 20, file));
        if f.u32()? != MAGIC {
            bail!("это не модель Whisper");
        }
        let mut n = [0; 11];
        for x in &mut n {
            *x = f.size()?;
        }
        let [vocab, audio_ctx, audio_state, audio_heads, audio_layers, text_ctx, text_state, text_heads, text_layers, mels, _] = n;
        let sizes = Sizes { vocab, audio_ctx, audio_state, audio_heads, audio_layers, text_ctx, text_state, text_heads, text_layers, mels };
        let sane = |state: usize, heads: usize, layers: usize| heads > 0 && state > 0 && state <= 4096 && state % heads == 0 && (1..=64).contains(&layers);
        if audio_ctx != 1500 || text_ctx != 448 || audio_state != text_state || !sane(audio_state, audio_heads, audio_layers) || !sane(text_state, text_heads, text_layers) {
            bail!("это не модель Whisper");
        }
        if !(51865..52000).contains(&vocab) {
            bail!("модели только для английского не поддерживаются");
        }
        if f.size()? != mels || f.size()? != BINS || mels > 256 {
            return Err(broken());
        }
        let filters = f.bytes(mels * BINS * 4)?.chunks_exact(4).map(|c| f32::from_le_bytes(c.try_into().unwrap())).collect();
        let known = f.size()?;
        if known > vocab {
            return Err(broken());
        }
        let pieces = (0..known).map(|_| f.size().and_then(|n| if n > 1024 { Err(broken()) } else { f.bytes(n) })).collect::<Result<_>>()?;

        let mut entries = vec![];
        while f.0.stream_position()? < len {
            entries.push(entry(&mut f, len)?);
        }
        let shapes: Vec<Shape> = entries.iter().map(|e| Shape { kind: e.shape.kind, ne: e.shape.ne.clone(), matrix: e.shape.matrix }).collect();
        let (store, tensors) = Store::new(devices, &shapes, true)?;
        let mut weights = HashMap::new();
        for (e, t) in entries.into_iter().zip(tensors) {
            f.0.seek(std::io::SeekFrom::Start(e.at))?;
            ggml::set(t, &f.bytes(e.bytes)?);
            weights.insert(e.name, t);
        }
        Ok(Self { sizes, filters, pieces, weights, _store: store })
    }

    /// Веса по имени; размеры сверяются: с чужими ggml уронил бы программу.
    pub fn get(&self, name: &str, ne: &[usize]) -> Result<Tensor> {
        let t = *self.weights.get(name).ok_or_else(broken)?;
        // SAFETY: тензор живёт в _store
        let have = unsafe { (*t).ne };
        let same = (0..4).all(|i| have[i] == ne.get(i).map_or(1, |&n| n as i64));
        if same { Ok(t) } else { Err(broken()) }
    }
}
