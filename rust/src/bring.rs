//! Перенос данных прежней версии (на Python): голоса, имя, папки, вид окна, счётчик распознанного. Только копирует и только
//! недостающее: прежняя папка не меняется, своё не затирается, повторный перенос ничего не удваивает.
use std::path::{Path, PathBuf};

use anyhow::{bail, Context, Result};
use serde_json::{json, Map, Value};

use crate::{estimate, models, people, places};

const SETTINGS: &str = "settings.json";

fn settings(home: &Path) -> Result<Map<String, Value>> {
    let p = home.join(SETTINGS);
    if !p.exists() {
        return Ok(Map::new());
    }
    let read = || -> Result<Map<String, Value>> { Ok(serde_json::from_str(&std::fs::read_to_string(&p)?)?) };
    read().with_context(|| format!("{} не читается", p.display()))
}

/// Из папки данных прежней версии (src) – в нынешнюю (home). -> что перенесено, строками.
pub fn bring(src: &Path, home: &Path) -> Result<Vec<String>> {
    if !src.join(SETTINGS).exists() && !src.join("voices").is_dir() {
        bail!("в {} нет данных soyka: ни settings.json, ни папки voices", src.display());
    }
    let (old, mut new) = (settings(src)?, settings(home)?); // испорченные настройки – до того, как что-то изменилось
    let mut out = vec![];

    let have = people::load(&home.join("voices"));
    let (mut brought, mut kept) = (0, 0);
    for (name, _) in people::load(&src.join("voices")) {
        if have.iter().any(|h| people::same_name(&h.0, &name)) {
            kept += 1;
            continue;
        }
        let file = PathBuf::from("voices").join(format!("{name}.npy"));
        std::fs::create_dir_all(home.join("voices"))?;
        std::fs::copy(src.join(&file), home.join(&file)).with_context(|| format!("голос {name}"))?;
        brought += 1;
    }
    out.push(format!("голоса: скопировано {brought}, уже были {kept}"));

    let mut names = vec![];
    for (key, title) in [("me", "имя"), ("models_dir", "папка моделей"), ("recordings_dir", "папка записей"), ("theme", "тема"), ("font", "шрифт"),
                         ("calm", "меньше движения"), ("glass", "стекло"), ("default_model", "модель по умолчанию")] {
        let Some(v) = old.get(key).filter(|_| !new.contains_key(key)) else { continue };
        let v = match v.as_str() {
            Some(m) if key == "default_model" && models::get(m).is_none() => continue, // такой модели здесь нет: останется своя
            // путь без диска – от прежней папки данных
            Some(p) if key.ends_with("_dir") && !p.is_empty() && !p.starts_with('~') => json!(src.join(p)),
            _ => v.clone(),
        };
        new.insert(key.into(), v);
        names.push(title);
    }
    if !names.is_empty() {
        places::write_whole(&home.join(SETTINGS), &places::pretty(&Value::Object(new)))?;
    }
    out.push(format!("настройки: {}", if names.is_empty() { "всё уже есть".into() } else { names.join(", ") }));

    let journal = PathBuf::from("calibration");
    let (runs, totals) = (journal.join("runs.jsonl"), journal.join("recognized.jsonl"));
    let mine = estimate::totals(&home.join(&runs), &home.join(&totals));
    let add: Vec<_> = estimate::totals(&src.join(&runs), &src.join(&totals)).into_iter().filter(|r| !mine.contains(r)).collect();
    if !add.is_empty() {
        // и свои старые дни, которых в счётчике ещё нет: из журнала прогонов он берёт только то, что раньше его первой строки
        let written = estimate::totals(Path::new(""), &home.join(&totals));
        for (date, sec) in mine.iter().filter(|r| !written.contains(r)).chain(&add) {
            estimate::log(&home.join(&totals), &json!({"date": date, "sec": sec}));
        }
    }
    out.push(format!("счётчик распознанного: добавлено записей {}", add.len()));
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_what_is_missing_and_only_once() {
        let d = crate::testing::folder("bring");
        let (src, home) = (d.join("прежняя"), d.join("новая"));
        let put = |p: PathBuf, text: &str| crate::results::write(&p, text).unwrap();
        let voice = |p: PathBuf, x: f32| {
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::fs::write(p, people::to_npy(&[vec![x, 0.0]])).unwrap();
        };
        assert!(bring(&src, &home).is_err() && !home.exists());
        voice(src.join("voices/Анна.npy"), 1.0);
        voice(src.join("voices/Борис.npy"), 2.0);
        voice(home.join("voices/анна.npy"), 3.0);
        put(src.join("settings.json"), r#"{"me": "Борис", "models_dir": "models", "default_model": "gigaam-v4-ctc", "font": "segoe"}"#);
        put(home.join("settings.json"), r#"{"font": "inter", "своё": 1}"#);
        put(src.join("calibration/runs.jsonl"), "{\"date\": \"2026-12-01T10:00:00\", \"audio_sec\": 60.0}\n{\"date\": \"2026-12-05T10:00:00\", \"audio_sec\": 5.0}\n");
        put(src.join("calibration/recognized.jsonl"), "{\"date\": \"2026-12-05T10:00:00\", \"sec\": 5.0}\n");
        put(home.join("calibration/recognized.jsonl"), "{\"date\": \"2026-12-09T10:00:00\", \"sec\": 7.0}\n");
        put(home.join("calibration/runs.jsonl"), "{\"date\": \"2026-12-07T10:00:00\", \"audio_sec\": 4.0}\n{\"date\": \"2026-12-08T10:00:00\", \"audio_sec\": 6.0}\n");
        for _ in 0..2 {
            bring(&src, &home).unwrap();
            let voices = people::load(&home.join("voices"));
            assert_eq!(voices, [("Борис".to_string(), vec![vec![2.0, 0.0]]), ("анна".into(), vec![vec![3.0, 0.0]])]);
            let s = settings(&home).unwrap();
            assert_eq!(Value::Object(s), json!({"font": "inter", "своё": 1, "me": "Борис", "models_dir": src.join("models")}));
            let sum: f64 = estimate::totals(&home.join("calibration/runs.jsonl"), &home.join("calibration/recognized.jsonl")).iter().map(|r| r.1).sum();
            assert_eq!(sum, 82.0);
        }
    }
}
