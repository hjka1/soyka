//! Обёртка над ggml: устройства, память под веса и кеши, граф вычислений.
use std::ffi::{c_void, CStr};
use std::ptr::{null, null_mut};

use anyhow::{bail, Result};

use super::sys;

pub use sys::{F16, F32, I32};

pub type Tensor = *mut sys::ggml_tensor;
pub type Kind = i32;

const NODES: usize = 4096; // у large-v3 в самом большом графе около 1500 действий

pub struct Card {
    pub index: usize,
    pub name: String,
    pub discrete: bool,
}

unsafe fn is_card(dev: *mut sys::device) -> bool {
    let kind = sys::ggml_backend_dev_type(dev);
    kind == sys::GPU || kind == sys::IGPU
}

pub fn cards() -> Vec<Card> {
    // SAFETY: номера – в пределах dev_count, строки живут, пока жива библиотека
    unsafe {
        (0..sys::ggml_backend_dev_count()).map(|index| (index, sys::ggml_backend_dev_get(index))).filter(|&(_, dev)| is_card(dev)).map(|(index, dev)| Card {
            index,
            name: CStr::from_ptr(sys::ggml_backend_dev_description(dev)).to_string_lossy().into_owned(),
            discrete: sys::ggml_backend_dev_type(dev) == sys::GPU,
        }).collect()
    }
}

/// Функция процессорной части ggml, которой нет в общем списке.
unsafe fn cpu_function(name: &CStr) -> *mut c_void {
    let dev = sys::ggml_backend_dev_by_type(sys::CPU);
    sys::ggml_backend_reg_get_proc_address(sys::ggml_backend_dev_backend_reg(dev), name.as_ptr())
}

/// На чём считается граф: видеокарта, если выбрана, и всегда процессор – на нём то, чего видеокарта не умеет.
pub struct Devices {
    all: Vec<*mut sys::backend>,
    card: bool,
}

impl Drop for Devices {
    fn drop(&mut self) {
        // SAFETY: созданы в new; всё, что ими пользуется, стоит в структурах полем выше и освобождается раньше
        self.all.iter().for_each(|&b| unsafe { sys::ggml_backend_free(b) });
    }
}

impl Devices {
    /// card – номер из cards().
    pub fn new(card: Option<usize>, threads: i32) -> Result<Self> {
        let mut it = Self { all: vec![], card: card.is_some() };
        // SAFETY: указатели проверяются сразу после получения
        unsafe {
            if let Some(index) = card {
                let dev = if index < sys::ggml_backend_dev_count() { sys::ggml_backend_dev_get(index) } else { null_mut() };
                let backend = if dev.is_null() || !is_card(dev) { null_mut() } else { sys::ggml_backend_dev_init(dev, null()) };
                if backend.is_null() {
                    bail!("видеокарта не запустилась");
                }
                it.all.push(backend);
            }
            let cpu = sys::ggml_backend_init_by_type(sys::CPU, null());
            if cpu.is_null() {
                bail!("процессор не подходит");
            }
            it.all.push(cpu);
            let set: Option<sys::set_n_threads> = std::mem::transmute(cpu_function(c"ggml_backend_set_n_threads"));
            if let Some(set) = set {
                set(cpu, threads.max(1));
            }
        }
        Ok(it)
    }

    /// Где держать матрицу весов: у процессора бывает раскладка, на которую он умножает быстрее.
    unsafe fn matrix_home(&self, kind: Kind, shape: &[i64]) -> Result<*mut sys::buffer_type> {
        let usual = sys::ggml_backend_get_default_buffer_type(self.all[0]);
        if self.card {
            return Ok(usual);
        }
        let extra: Option<sys::get_extra_bufts> = std::mem::transmute(cpu_function(c"ggml_backend_dev_get_extra_bufts"));
        let dev = sys::ggml_backend_get_device(self.all[0]);
        let mut next = extra.map_or(null_mut(), |f| f(dev));
        while !next.is_null() && !(*next).is_null() {
            let g = Graph::new()?;
            let w = g.tensor(kind, shape);
            let product = g.mul_mat(w, g.tensor(F32, &[shape[0], 1500]));
            let empty = sys::ggml_backend_buft_alloc_buffer(*next, 0); // раскладку устройство узнаёт по буферу
            (*w).buffer = empty;
            let fits = sys::ggml_backend_dev_supports_op(dev, product);
            sys::ggml_backend_buffer_free(empty);
            if fits {
                return Ok(*next);
            }
            next = next.add(1);
        }
        Ok(usual)
    }
}

/// Тензоры, которые живут дольше одного графа: веса и кеши внимания.
pub struct Store {
    parts: Vec<(*mut sys::buffer_type, *mut sys::ggml_context, *mut sys::buffer)>,
}

pub struct Shape {
    pub kind: Kind,
    pub ne: Vec<i64>,
    /// Матрица, на которую умножают.
    pub matrix: bool,
}

impl Drop for Store {
    fn drop(&mut self) {
        // SAFETY: созданы в new и больше нигде не освобождаются; null ggml пропускает
        self.parts.iter().for_each(|&(_, ctx, buffer)| unsafe {
            sys::ggml_backend_buffer_free(buffer);
            sys::ggml_free(ctx);
        });
    }
}

impl Store {
    pub fn new(devices: &Devices, shapes: &[Shape], weights: bool) -> Result<(Self, Vec<Tensor>)> {
        let mut store = Self { parts: vec![] };
        let mut made = vec![];
        // SAFETY: формы проверены вызывающим; указатели проверяются сразу после получения
        unsafe {
            for s in shapes {
                let home = if s.matrix { devices.matrix_home(s.kind, &s.ne)? } else { sys::ggml_backend_get_default_buffer_type(devices.all[0]) };
                let ctx = match store.parts.iter().find(|p| p.0 == home) {
                    Some(p) => p.1,
                    None => {
                        let ctx = sys::ggml_init(sys::ggml_init_params { mem_size: shapes.len() * sys::ggml_tensor_overhead(), mem_buffer: null_mut(), no_alloc: true });
                        if ctx.is_null() {
                            bail!("не хватило памяти");
                        }
                        store.parts.push((home, ctx, null_mut()));
                        ctx
                    }
                };
                made.push(sys::ggml_new_tensor(ctx, s.kind, s.ne.len() as i32, s.ne.as_ptr()));
            }
            for (home, ctx, buffer) in &mut store.parts {
                *buffer = sys::ggml_backend_alloc_ctx_tensors_from_buft(*ctx, *home);
                if buffer.is_null() {
                    bail!(no_memory(devices.card));
                }
                sys::ggml_backend_buffer_clear(*buffer, 0);
                if weights {
                    sys::ggml_backend_buffer_set_usage(*buffer, sys::USAGE_WEIGHTS);
                }
            }
        }
        Ok((store, made))
    }
}

fn no_memory(card: bool) -> &'static str {
    if card { "не хватило памяти видеокарты" } else { "не хватило памяти" }
}

/// Байты числа, как их хранит ggml.
pub trait Plain: Copy {}
impl Plain for u8 {}
impl Plain for u16 {}
impl Plain for i32 {}
impl Plain for f32 {}

/// Записать тензор целиком.
pub fn set<T: Plain>(t: Tensor, data: &[T]) {
    // SAFETY: у тензора есть память (его граф уже размещён или он из Store), размер сверен
    unsafe {
        assert_eq!(std::mem::size_of_val(data), sys::ggml_nbytes(t), "размер тензора");
        sys::ggml_backend_tensor_set(t, data.as_ptr().cast(), 0, std::mem::size_of_val(data));
    }
}

/// Прочитать тензор целиком: числа f32.
pub fn get(t: Tensor, out: &mut Vec<f32>) {
    // SAFETY: граф с этим тензором посчитан, а новый ещё не размещён
    unsafe {
        assert_eq!((*t).kind, F32);
        out.resize(sys::ggml_nelements(t) as usize, 0.0);
        sys::ggml_backend_tensor_get(t, out.as_mut_ptr().cast(), 0, sys::ggml_nbytes(t));
    }
}

/// Считает графы, один за другим.
pub struct Runner {
    sched: *mut sys::scheduler,
    card: bool,
}

impl Drop for Runner {
    fn drop(&mut self) {
        // SAFETY: создан в new
        unsafe { sys::ggml_backend_sched_free(self.sched) }
    }
}

impl Runner {
    pub fn new(devices: &Devices) -> Result<Self> {
        // SAFETY: устройства живут дольше: в структурах Runner стоит полем выше
        let sched = unsafe { sys::ggml_backend_sched_new(devices.all.as_ptr().cast_mut(), null_mut(), devices.all.len() as i32, NODES, false, true) };
        if sched.is_null() {
            bail!("не хватило памяти");
        }
        Ok(Self { sched, card: devices.card })
    }

    /// Посчитать; fill записывает входы. Ответы читать до следующего run.
    pub fn run(&mut self, g: &Graph, fill: impl FnOnce()) -> Result<()> {
        // SAFETY: граф и его тензоры живы, пока жив g
        unsafe {
            sys::ggml_backend_sched_reset(self.sched);
            if !sys::ggml_backend_sched_alloc_graph(self.sched, g.graph) {
                bail!(no_memory(self.card));
            }
            fill();
            if sys::ggml_backend_sched_graph_compute(self.sched, g.graph) != sys::SUCCESS {
                bail!("вычисление не удалось");
            }
        }
        Ok(())
    }
}

/// Описание вычислений. Методы ничего не считают, а добавляют действие и отдают тензор с будущим ответом.
/// Размеры в ggml идут от самого частого: [в строке, строк, слоёв].
pub struct Graph {
    ctx: *mut sys::ggml_context,
    graph: *mut sys::ggml_cgraph,
}

impl Drop for Graph {
    fn drop(&mut self) {
        // SAFETY: создан в new; graph лежит внутри ctx
        unsafe { sys::ggml_free(self.ctx) }
    }
}

// SAFETY во всех методах: ctx жив, тензоры – из этого графа или из Store, который дольше живёт; неверные размеры ggml
// ловит сам и роняет программу, поэтому формы весов сверяет model.rs
impl Graph {
    pub fn new() -> Result<Self> {
        unsafe {
            let size = sys::ggml_tensor_overhead() * NODES + sys::ggml_graph_overhead_custom(NODES, false);
            let ctx = sys::ggml_init(sys::ggml_init_params { mem_size: size, mem_buffer: null_mut(), no_alloc: true });
            if ctx.is_null() {
                bail!("не хватило памяти");
            }
            Ok(Self { ctx, graph: sys::ggml_new_graph_custom(ctx, NODES, false) })
        }
    }

    fn tensor(&self, kind: Kind, ne: &[i64]) -> Tensor {
        unsafe { sys::ggml_new_tensor(self.ctx, kind, ne.len() as i32, ne.as_ptr()) }
    }

    /// Вход: заполняется в Runner::run.
    pub fn input(&self, kind: Kind, ne: &[i64]) -> Tensor {
        let t = self.tensor(kind, ne);
        unsafe { sys::ggml_set_input(t) };
        t
    }

    /// Посчитать t, и ответ понадобится снаружи.
    pub fn output(&self, t: Tensor) {
        unsafe {
            sys::ggml_set_output(t);
            sys::ggml_build_forward_expand(self.graph, t);
        }
    }

    /// Посчитать from и записать в to.
    pub fn store(&self, from: Tensor, to: Tensor) {
        unsafe { sys::ggml_build_forward_expand(self.graph, sys::ggml_cpy(self.ctx, from, to)) }
    }

    pub fn add(&self, a: Tensor, b: Tensor) -> Tensor {
        unsafe { sys::ggml_add(self.ctx, a, b) }
    }

    pub fn mul_mat(&self, w: Tensor, x: Tensor) -> Tensor {
        unsafe { sys::ggml_mul_mat(self.ctx, w, x) }
    }

    /// Whisper учили с точной GELU, а не с приближением через tanh.
    pub fn gelu(&self, x: Tensor) -> Tensor {
        unsafe { sys::ggml_gelu_erf(self.ctx, x) }
    }

    pub fn norm(&self, x: Tensor, w: Tensor, b: Tensor) -> Tensor {
        unsafe { sys::ggml_add(self.ctx, sys::ggml_mul(self.ctx, sys::ggml_norm(self.ctx, x, 1e-5), w), b) }
    }

    /// Свёртка по времени, поля – половина ширины.
    pub fn conv(&self, w: Tensor, x: Tensor, stride: i32) -> Tensor {
        unsafe { sys::ggml_conv_1d_ph(self.ctx, w, x, stride, 1) }
    }

    pub fn transpose(&self, x: Tensor) -> Tensor {
        unsafe { sys::ggml_cont(self.ctx, sys::ggml_transpose(self.ctx, x)) }
    }

    pub fn rows(&self, table: Tensor, which: Tensor) -> Tensor {
        unsafe { sys::ggml_get_rows(self.ctx, table, which) }
    }

    pub fn cast(&self, x: Tensor, kind: Kind) -> Tensor {
        unsafe { sys::ggml_cast(self.ctx, x, kind) }
    }

    /// n чисел тензора, начиная с from.
    pub fn slice(&self, t: Tensor, from: usize, n: usize) -> Tensor {
        unsafe { sys::ggml_view_1d(self.ctx, t, n as i64, from * sys::ggml_element_size(t)) }
    }

    /// Строки по width чисел, начиная с числа from -> [width / heads, count, heads]: у каждой головы внимания своя часть.
    pub fn heads(&self, t: Tensor, from: usize, width: usize, count: usize, heads: usize) -> Tensor {
        unsafe {
            let size = sys::ggml_element_size(t);
            sys::ggml_view_3d(self.ctx, t, (width / heads) as i64, count as i64, heads as i64, width * size, width / heads * size, from * size)
        }
    }

    /// Часть одной головы: [width / heads, count].
    pub fn head(&self, t: Tensor, from: usize, width: usize, count: usize, heads: usize, head: usize) -> Tensor {
        unsafe {
            let size = sys::ggml_element_size(t);
            sys::ggml_view_2d(self.ctx, t, (width / heads) as i64, count as i64, width * size, (from + head * width / heads) * size)
        }
    }

    pub fn dense(&self, t: Tensor) -> Tensor {
        unsafe { sys::ggml_cont(self.ctx, t) }
    }

    /// Внимание: q, k, v – из heads(); mask – кому что видно, null – видно всё. Ответ – [ширина, вопросов].
    pub fn attention(&self, q: Tensor, k: Tensor, v: Tensor, mask: Tensor) -> Tensor {
        unsafe {
            let [each, asked, heads, _] = (*q).ne;
            let x = sys::ggml_flash_attn_ext(self.ctx, q, k, v, mask, 1.0 / (each as f32).sqrt(), 0.0, 0.0);
            sys::ggml_reshape_2d(self.ctx, x, each * heads, asked)
        }
    }
}
