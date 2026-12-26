//! Функции ggml, которые нужны движку. Библиотеки – ggml.dll и ggml-base.dll рядом с программой, те же, на которых
//! transcribe.cpp считает GigaAM. Описания – по заголовкам этой версии: transcribe-cpp-sys 0.6.0, ggml/include (ggml 1.1.0);
//! поменяется версия – сверить.
#![allow(non_camel_case_types)]
use std::ffi::{c_char, c_int, c_void};

macro_rules! opaque {
    ($($name:ident)*) => { $(#[repr(C)] pub struct $name { _own: [u8; 0] })* };
}
opaque!(ggml_context ggml_cgraph backend buffer buffer_type device registry scheduler);

pub const F32: c_int = 0;
pub const F16: c_int = 1;
pub const I32: c_int = 26;
pub const TYPE_COUNT: c_int = 44;

pub const CPU: c_int = 0;
pub const GPU: c_int = 1;
pub const IGPU: c_int = 2;

pub const USAGE_WEIGHTS: c_int = 1;
pub const SUCCESS: c_int = 0;

/// Начало структуры: дальше есть ещё поля, поэтому создаёт её только ggml.
#[repr(C)]
pub struct ggml_tensor {
    pub kind: c_int,
    pub buffer: *mut buffer,
    pub ne: [i64; 4],
}

#[repr(C)]
pub struct ggml_init_params {
    pub mem_size: usize,
    pub mem_buffer: *mut c_void,
    pub no_alloc: bool,
}

type T = *mut ggml_tensor;
type Ctx = *mut ggml_context;

pub type set_n_threads = unsafe extern "C" fn(*mut backend, c_int);
pub type get_extra_bufts = unsafe extern "C" fn(*mut device) -> *mut *mut buffer_type;

#[link(name = "ggml", kind = "raw-dylib")]
extern "C" {
    pub fn ggml_backend_dev_count() -> usize;
    pub fn ggml_backend_dev_get(index: usize) -> *mut device;
    pub fn ggml_backend_dev_by_type(kind: c_int) -> *mut device;
    pub fn ggml_backend_init_by_type(kind: c_int, params: *const c_char) -> *mut backend;
}

#[link(name = "ggml-base", kind = "raw-dylib")]
extern "C" {
    pub fn ggml_init(params: ggml_init_params) -> Ctx;
    pub fn ggml_free(ctx: Ctx);
    pub fn ggml_tensor_overhead() -> usize;
    pub fn ggml_graph_overhead_custom(size: usize, grads: bool) -> usize;
    pub fn ggml_new_graph_custom(ctx: Ctx, size: usize, grads: bool) -> *mut ggml_cgraph;
    pub fn ggml_build_forward_expand(graph: *mut ggml_cgraph, t: T);
    pub fn ggml_new_tensor(ctx: Ctx, kind: c_int, dims: c_int, ne: *const i64) -> T;
    pub fn ggml_set_input(t: T);
    pub fn ggml_set_output(t: T);
    pub fn ggml_nbytes(t: *const ggml_tensor) -> usize;
    pub fn ggml_nelements(t: *const ggml_tensor) -> i64;
    pub fn ggml_element_size(t: *const ggml_tensor) -> usize;
    pub fn ggml_blck_size(kind: c_int) -> i64;
    pub fn ggml_type_size(kind: c_int) -> usize;

    pub fn ggml_cpy(ctx: Ctx, from: T, to: T) -> T;
    pub fn ggml_add(ctx: Ctx, a: T, b: T) -> T;
    pub fn ggml_mul(ctx: Ctx, a: T, b: T) -> T;
    pub fn ggml_mul_mat(ctx: Ctx, a: T, b: T) -> T;
    pub fn ggml_gelu_erf(ctx: Ctx, a: T) -> T;
    pub fn ggml_norm(ctx: Ctx, a: T, eps: f32) -> T;
    pub fn ggml_conv_1d_ph(ctx: Ctx, kernel: T, data: T, stride: c_int, dilation: c_int) -> T;
    pub fn ggml_cont(ctx: Ctx, a: T) -> T;
    pub fn ggml_transpose(ctx: Ctx, a: T) -> T;
    pub fn ggml_get_rows(ctx: Ctx, a: T, rows: T) -> T;
    pub fn ggml_cast(ctx: Ctx, a: T, kind: c_int) -> T;
    pub fn ggml_reshape_2d(ctx: Ctx, a: T, ne0: i64, ne1: i64) -> T;
    pub fn ggml_view_1d(ctx: Ctx, a: T, ne0: i64, offset: usize) -> T;
    pub fn ggml_view_2d(ctx: Ctx, a: T, ne0: i64, ne1: i64, nb1: usize, offset: usize) -> T;
    pub fn ggml_view_3d(ctx: Ctx, a: T, ne0: i64, ne1: i64, ne2: i64, nb1: usize, nb2: usize, offset: usize) -> T;
    pub fn ggml_flash_attn_ext(ctx: Ctx, q: T, k: T, v: T, mask: T, scale: f32, max_bias: f32, logit_softcap: f32) -> T;

    pub fn ggml_backend_free(b: *mut backend);
    pub fn ggml_backend_get_device(b: *mut backend) -> *mut device;
    pub fn ggml_backend_get_default_buffer_type(b: *mut backend) -> *mut buffer_type;
    pub fn ggml_backend_alloc_ctx_tensors_from_buft(ctx: Ctx, kind: *mut buffer_type) -> *mut buffer;
    pub fn ggml_backend_buft_alloc_buffer(kind: *mut buffer_type, size: usize) -> *mut buffer;
    pub fn ggml_backend_buffer_free(b: *mut buffer);
    pub fn ggml_backend_buffer_clear(b: *mut buffer, value: u8);
    pub fn ggml_backend_buffer_set_usage(b: *mut buffer, usage: c_int);
    pub fn ggml_backend_tensor_set(t: T, data: *const c_void, offset: usize, size: usize);
    pub fn ggml_backend_tensor_get(t: *const ggml_tensor, data: *mut c_void, offset: usize, size: usize);

    pub fn ggml_backend_dev_type(d: *mut device) -> c_int;
    pub fn ggml_backend_dev_description(d: *mut device) -> *const c_char;
    pub fn ggml_backend_dev_init(d: *mut device, params: *const c_char) -> *mut backend;
    pub fn ggml_backend_dev_backend_reg(d: *mut device) -> *mut registry;
    pub fn ggml_backend_dev_supports_op(d: *mut device, op: *const ggml_tensor) -> bool;
    pub fn ggml_backend_reg_get_proc_address(r: *mut registry, name: *const c_char) -> *mut c_void;

    pub fn ggml_backend_sched_new(backends: *mut *mut backend, kinds: *mut *mut buffer_type, n: c_int, size: usize, parallel: bool, op_offload: bool) -> *mut scheduler;
    pub fn ggml_backend_sched_free(s: *mut scheduler);
    pub fn ggml_backend_sched_reset(s: *mut scheduler);
    pub fn ggml_backend_sched_alloc_graph(s: *mut scheduler, graph: *mut ggml_cgraph) -> bool;
    pub fn ggml_backend_sched_graph_compute(s: *mut scheduler, graph: *mut ggml_cgraph) -> c_int;
}
