//! Готовые статические библиотеки ggml (Vulkan, три сборки для процессора) – их скачивает prebuilt.py.
use std::path::PathBuf;

fn main() {
    println!("cargo:rerun-if-env-changed=GGML_DIR");
    let own = || PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap()).join("../../target/ggml");
    let dir = std::env::var_os("GGML_DIR").map_or_else(own, PathBuf::from).join("lib");
    println!("cargo:rerun-if-changed={}", dir.display());
    assert!(dir.join("ggml.lib").exists(), "нет библиотек ggml в {}: venv\\Scripts\\python rust\\prebuilt.py", dir.display());
    println!("cargo:rustc-link-search=native={}", dir.display());
    for lib in ["ggml", "ggml-base", "ggml-cpu-hsw", "ggml-cpu-x64", "ggml-cpu-sse", "ggml-vulkan"] {
        println!("cargo:rustc-link-lib=static={lib}");
    }
    println!("cargo:rustc-link-lib=advapi32"); // реестр: ggml узнаёт из него название процессора
}
