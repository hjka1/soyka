//! Ход распознавания по этапам – файл служебные\<запись>.progress.txt (progress.py).
use std::path::{Path, PathBuf};
use std::time::Instant;

use crate::results;

pub fn hms(sec: f64) -> String {
    let s = sec.max(0.0).round_ties_even() as u64;
    format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
}

/// Сколько осталось при равномерной скорости; None, пока данных мало.
fn eta(elapsed: f64, frac: f64) -> Option<f64> {
    (frac >= 0.01 && elapsed >= 5.0).then(|| elapsed * (1.0 - frac) / frac)
}

pub struct Progress {
    path: PathBuf,
    name: String,
    stages: Vec<String>,
    pub index: usize, // какой этап идёт; stages.len() – всё
    done: Vec<(String, f64)>,
    line: String,
    t0: Instant,
    stage_t0: Instant,
    written: Option<Instant>,
    running: bool,
}

impl Progress {
    pub fn new(recording: &Path, stages: Vec<String>) -> Self {
        let now = Instant::now();
        Self { path: results::recording_file(recording, results::PROGRESS), name: results::name(recording), stages, index: 0,
               done: vec![], line: String::new(), t0: now, stage_t0: now, written: None, running: false }
    }

    pub fn stage(&mut self, name: &str) {
        self.close();
        self.index = self.stages.iter().position(|s| s == name).unwrap_or(self.index + 1);
        (self.stage_t0, self.running) = (Instant::now(), true);
        self.line.clear();
        self.write(true, "");
    }

    pub fn update(&mut self, done: f64, total: f64, what: &str) {
        let (frac, passed) = (if total > 0.0 { (done / total).min(1.0) } else { 0.0 }, self.stage_t0.elapsed().as_secs_f64());
        self.line = format!("{what} | {:.0}% | прошло {}", frac * 100.0, hms(passed));
        if let Some(left) = eta(passed, frac) {
            self.line += &format!(" | осталось ~{}", hms(left));
        }
        self.write(false, "");
    }

    /// Последняя строка файла: «Готово», «Остановлено: …» или «Ошибка: …».
    pub fn end(&mut self, text: &str) {
        self.close();
        self.write(true, text);
    }

    pub fn fail(&mut self, error: &str) {
        let at = if self.running { format!(" на этапе «{}»", self.stages[self.index]) } else { String::new() };
        self.running = false;
        self.write(true, &format!("Ошибка{at}: {error}"));
    }

    fn close(&mut self) {
        if std::mem::take(&mut self.running) {
            self.done.push((self.stages[self.index].clone(), self.stage_t0.elapsed().as_secs_f64()));
        }
    }

    fn text(&self, last: &str) -> String {
        let mut out = vec![self.name.clone(), String::new()];
        out.extend(self.done.iter().map(|(n, sec)| format!("[x] {n} — {}", hms(*sec))));
        if !last.is_empty() {
            out.extend([String::new(), last.into()]);
        } else if self.running {
            out.push(format!("[>] {} (этап {} из {})", self.stages[self.index], self.index + 1, self.stages.len()));
            if !self.line.is_empty() {
                out.push(format!("    {}", self.line));
            }
            out.extend(self.stages[self.index + 1..].iter().map(|s| format!("[ ] {s}")));
        }
        let now = chrono::Local::now().format("%H:%M:%S");
        out.extend([String::new(), format!("Всего прошло {}, обновлено {now}", hms(self.t0.elapsed().as_secs_f64()))]);
        out.join("\n") + "\n"
    }

    fn write(&mut self, now: bool, last: &str) {
        if now || self.written.is_none_or(|t| t.elapsed().as_secs() >= 3) {
            self.written = Some(Instant::now());
            results::write(&self.path, &self.text(last)).ok(); // занят другой программой: ход не важнее расшифровки
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_shows_stages_and_the_end() {
        let rec = crate::testing::folder("progress").join("В.m4a");
        let mut p = Progress::new(&rec, vec!["Подготовка аудио".into(), "Распознавание".into()]);
        p.stage("Подготовка аудио");
        let read = || results::read_text(&results::recording_file(&rec, results::PROGRESS)).unwrap();
        assert!(read().starts_with("В.m4a\n\n[>] Подготовка аудио (этап 1 из 2)\n[ ] Распознавание\n"));
        p.stage("Распознавание");
        p.end("Готово");
        assert!(read().starts_with("В.m4a\n\n[x] Подготовка аудио — 0:00:00\n[x] Распознавание — 0:00:00\n\nГотово\n\nВсего прошло"));
        p.stage("Подготовка аудио");
        p.update(1.0, 4.0, "00:00:15");
        assert!(!read().contains("25%")); // не чаще раза в 3 секунды
        p.written = None;
        p.update(1.0, 4.0, "00:00:15");
        assert!(read().contains("    00:00:15 | 25% | прошло 0:00:00\n"));
        p.fail("нет звука");
        assert!(read().contains("Ошибка на этапе «Подготовка аудио»: нет звука"));
        assert_eq!((hms(3725.4), eta(10.0, 0.5), eta(1.0, 0.5)), ("1:02:05".into(), Some(10.0), None));
    }
}
