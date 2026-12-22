fn main() {
    println!("cargo:rerun-if-changed=../../ui"); // страница встроена в программу
    tauri_build::build();
}
