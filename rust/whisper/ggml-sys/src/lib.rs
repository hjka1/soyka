//! Функции ggml v0.22.0 как есть. bindings.rs сделан bindgen из заголовков той же версии (server/libs/include у vibe,
//! коммит 0a957b0, Windows x64) и лежит готовым, чтобы для сборки не нужен был libclang.
#![allow(non_camel_case_types, non_snake_case, non_upper_case_globals, dead_code, improper_ctypes)]
#![allow(clippy::all)]

include!("bindings.rs");

mod cpu_variant;
