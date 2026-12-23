//! Прогон одной записи: звук -> текст -> роли -> файлы рядом с записью -> журнал (pipeline.py).
//! Пауза держит на месте; «Стоп» сохраняет распознанное в .partial.json, и следующий прогон продолжит с этого куска.
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Instant;

use anyhow::{bail, Result};
use serde_json::{json, Value};

use crate::results::{self, ts, Res, AUTO, PARTIAL, SPEAKERS, SRT, TEXT};
use crate::{asr, audio, chunks, cpu, estimate, live, models, people, places, round, speakers, whisper, Segment, Src, Word, SR};

pub const STAGE_AUDIO: &str = "Подготовка аудио";
pub const STAGE_TEXT: &str = "Распознавание";
const STOP_MARK: &str = "[остановлено на ";
const NOT_STARTED: &str = "до начала распознавания";

/// Общее для всей очереди.
#[derive(Debug, Clone, PartialEq)]
pub struct Options {
    pub asr: String,
    pub device: String,
    pub model: Option<String>, // размер Whisper
    pub lang: String,
    pub speakers: bool,
    pub threads: usize, // 0 – по процессору
    pub threshold: f64,
    pub voice_sim: f64,
}

impl Default for Options {
    fn default() -> Self {
        Self { asr: asr::TAG.into(), device: "cpu".into(), model: None, lang: "auto".into(), speakers: true, threads: 0, threshold: 0.9, voice_sim: 0.6 }
    }
}

impl Options {
    /// Метка модели: ключ в «Моделях» и папка результатов.
    pub fn tag(&self) -> String {
        if self.asr == models::WHISPER { format!("whisper-{}", self.model.as_deref().unwrap_or("medium")) } else { self.asr.clone() }
    }

    /// Настроить под модель: устройства у всех одни, а языки у каждой свои.
    pub fn choose(&mut self, m: &models::Model) {
        (self.asr, self.model) = (m.asr.into(), m.size.map(String::from));
        if !m.speaks(&self.lang) {
            self.lang = "auto".into();
        }
    }
}

/// Одна запись и то, что у неё своё.
#[derive(Debug, Clone)]
pub struct Job {
    pub recording: PathBuf,
    pub clusters: i64, // участников; -1 – определить, 1 – без разметки голосов
    pub people: Vec<String>,
    pub restart: bool, // не продолжать с места остановки и не брать текст на ходу
    pub speakers: bool,
    pub tag: String,  // модель (Options::tag)
    pub lang: String, // auto – модель определит сама
}

#[derive(Debug, Default)]
pub struct Outcome {
    pub skipped: bool,
    pub stopped: String, // где остановили; пусто – дошло до конца
    pub resumed: bool,
    pub people: Option<usize>,
    pub audio_sec: f64,
    pub text_sec: f64,
    pub from_live: usize, // кусков взято из текста на ходу
    pub roles_sec: Option<f64>,
}

// ---------------------------------------------------------------- пауза и остановка

/// «Пауза», «Продолжить», «Стоп»: зовутся из другого потока.
#[derive(Default)]
pub struct Stop {
    state: Mutex<(bool, bool)>, // остановка, пауза
    changed: Condvar,
}

impl Stop {
    fn set(&self, change: impl FnOnce(&mut (bool, bool))) {
        change(&mut self.state.lock().unwrap());
        self.changed.notify_all();
    }

    pub fn pause(&self, on: bool) {
        self.set(|s| s.1 = on);
    }

    pub fn now(&self) {
        self.set(|s| s.0 = true);
    }

    pub fn requested(&self) -> bool {
        self.state.lock().unwrap().0
    }

    /// Подождать, если на паузе. true – надо останавливаться.
    pub fn wait(&self) -> bool {
        self.changed.wait_while(self.state.lock().unwrap(), |s| s.1 && !s.0).unwrap().0
    }
}

/// Остановлено во время поиска речи или ролей.
#[derive(Debug)]
pub struct Stopped;
impl std::fmt::Display for Stopped {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("остановлено")
    }
}
impl std::error::Error for Stopped {}

/// Кому рассказывать о ходе прогона: окно, терминал.
pub trait Report {
    fn stage(&mut self, name: &str);
    fn update(&mut self, done: f64, total: f64, what: &str);
    fn note(&mut self, text: &str);
    /// Последнее слово прогона: «Готово» или «Остановлено: …».
    fn end(&mut self, text: &str);
    fn fail(&mut self, error: &str);
}

pub fn stages(job: &Job) -> Vec<String> {
    let mut out = vec![STAGE_AUDIO.to_string(), STAGE_TEXT.to_string()];
    if job.speakers {
        out.extend(speakers::stages(job.clusters));
    }
    out
}

// ---------------------------------------------------------------- текст записи

/// Есть текст, и распознавание не было прервано.
pub fn text_complete(path: &Path) -> bool {
    use std::io::{Read, Seek, SeekFrom};
    let tail = || -> std::io::Result<String> { // только хвост: окно спрашивает часто
        let mut f = std::fs::File::open(path)?;
        let len = f.metadata()?.len();
        f.seek(SeekFrom::Start(len.saturating_sub(4096)))?;
        let mut b = vec![];
        f.read_to_end(&mut b)?;
        Ok(String::from_utf8_lossy(&b).into_owned())
    };
    tail().is_ok_and(|t| !t.trim_end().lines().last().is_some_and(|l| l.starts_with(STOP_MARK)))
}

/// Распознанное: фразы, границы всех кусков, первый ещё не распознанный, до какой секунды распознано, язык.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Text {
    pub segments: Vec<Segment>,
    pub spans: Vec<(f64, f64)>,
    pub next: usize,
    pub pos: f64,
    pub detected: Option<String>, // язык, который Whisper определил сам
}

impl Text {
    fn words(&self) -> Vec<(Word, Option<Src>)> {
        self.segments.iter().flat_map(|s| s.words.iter().map(|w| (w.clone(), s.src))).collect()
    }

    fn state(&self, job: &Job) -> Value {
        let recording = &job.recording;
        let (size, mtime) = live::fingerprint(recording).unwrap_or_default();
        let src = |s: &Segment| s.src.map_or("", |s| if s == Src::Mic { "mic" } else { "sys" });
        let segs: Vec<Value> = self.segments.iter().map(|s| json!([s.start, s.end, s.text,
            s.words.iter().map(|w| json!([w.start, w.end, w.text])).collect::<Vec<_>>(), src(s)])).collect();
        json!({"version": 1, "media": results::name(recording), "size": size, "mtime": mtime, "tag": job.tag, "lang": job.lang, "words": true,
               "spans": self.spans, "next": self.next, "pos": self.pos, "detected": self.detected, "segments": segs})
    }

    fn restore(v: &Value) -> Option<Self> {
        let pair = |v: &Value| Some((v[0].as_f64()?, v[1].as_f64()?));
        let segments = v["segments"].as_array()?.iter().map(|s| {
            let words = s[3].as_array()?.iter().map(|w| Some(Word { start: w[0].as_f64()?, end: w[1].as_f64()?, text: w[2].as_str()?.into() })).collect::<Option<_>>()?;
            let src = match s[4].as_str() { Some("mic") => Some(Src::Mic), Some("sys") => Some(Src::Sys), _ => None };
            Some(Segment { start: s[0].as_f64()?, end: s[1].as_f64()?, text: s[2].as_str()?.into(), words, src })
        }).collect::<Option<Vec<_>>>()?;
        let spans = v["spans"].as_array()?.iter().map(pair).collect::<Option<Vec<_>>>()?;
        let next = v["next"].as_u64()? as usize;
        (next <= spans.len()).then_some(Self { segments, spans, next, pos: v["pos"].as_f64()?, detected: v["detected"].as_str().map(String::from) })
    }
}

/// Сохранённое место остановки или почему продолжить нельзя (пусто – его нет).
pub fn resumable(job: &Job) -> Result<Text, String> {
    let p = Res::of(&job.recording, &job.tag).path(PARTIAL);
    if !p.exists() || job.restart {
        return Err(String::new());
    }
    let state: Value = std::fs::read_to_string(&p).ok().and_then(|t| serde_json::from_str(&t).ok()).ok_or("файл места остановки не читается")?;
    if state["version"] != 1 {
        return Err("место остановки записано другой версией sayso".into());
    }
    let media = (state["size"].as_u64().unwrap_or(0), state["mtime"].as_f64().unwrap_or(0.0));
    if state["media"] != results::name(&job.recording) || Some(media) != live::fingerprint(&job.recording) {
        return Err("файл записи изменился после остановки".into());
    }
    if state["lang"] != job.lang.as_str() && models::get(&job.tag).is_none_or(|m| !m.language_free()) {
        return Err(format!("язык был «{}», теперь «{}»", state["lang"].as_str().unwrap_or(""), job.lang));
    }
    if job.speakers && state["words"] != true {
        return Err("текст распознан без времени слов, а оно нужно для ролей".into());
    }
    Text::restore(&state).ok_or("файл места остановки повреждён".into())
}

/// Готово то, что просили: текст и, если нужно, роли.
pub fn done(job: &Job) -> bool {
    let res = Res::of(&job.recording, &job.tag);
    text_complete(&res.path(TEXT)) && (!job.speakers || res.path(SPEAKERS).exists())
}

// ---------------------------------------------------------------- прогон

enum Model {
    Gigaam(asr::Recognizer),
    Whisper(whisper::Engine),
}

impl Model {
    fn load(o: &Options, models_dir: &Path) -> Result<Self> {
        let threads = o.threads as i32;
        let Some(m) = models::get(&o.tag()) else { bail!("Модели «{}» нет в этой версии: выберите другую", o.tag()) };
        if m.asr != models::WHISPER {
            return Ok(Self::Gigaam(asr::Recognizer::load(&m.file(models_dir), &o.device, threads)?));
        }
        let card = asr::device_of(&o.device)?;
        let card = (o.device != "cpu").then_some(card.description.as_str());
        Ok(Self::Whisper(whisper::Engine::load(&m.file(models_dir), card, threads)?))
    }

    /// Кусок записи -> фразы; None – остановили посреди куска.
    fn recognize_at(&mut self, samples: &[f32], lo: f64, hi: f64, stop: &Stop) -> Result<Option<Vec<Segment>>> {
        match self {
            Self::Gigaam(m) => m.recognize_at(samples, lo, hi).map(Some),
            Self::Whisper(m) => m.recognize_at(samples, lo, hi, stop),
        }
    }
}

/// Модель загружается один раз на очередь.
pub struct Runner {
    pub opts: Options,
    models_dir: PathBuf,
    model: Option<Model>,
}

impl Runner {
    pub fn new(mut opts: Options, models_dir: PathBuf) -> Self {
        if opts.threads == 0 {
            opts.threads = cpu::threads();
        }
        Self { opts, models_dir, model: None }
    }

    pub fn loaded(&self) -> bool {
        self.model.is_some()
    }

    pub fn load(&mut self) -> Result<()> {
        cpu::pin(self.opts.threads);
        cpu::full_speed();
        if self.model.is_none() {
            self.model = Some(Model::load(&self.opts, &self.models_dir)?);
        }
        Ok(())
    }

    pub fn run(&mut self, job: &Job, stop: &Arc<Stop>, report: &mut dyn Report) -> Result<Outcome> {
        if !job.restart && done(job) {
            return Ok(Outcome { skipped: true, ..Default::default() });
        }
        let r = self.load().and_then(|_| self.go(job, stop, report));
        match &r {
            Ok(o) if o.stopped.is_empty() => report.end("Готово"),
            Ok(o) => report.end(&format!("Остановлено: {}", o.stopped)),
            Err(e) => report.fail(&format!("{e:#}")),
        }
        r
    }

    fn go(&mut self, job: &Job, stop: &Arc<Stop>, report: &mut dyn Report) -> Result<Outcome> {
        let (rec, res) = (&job.recording, Res::of(&job.recording, &job.tag));
        let mut out = Outcome::default();
        let had = text_complete(&res.path(TEXT)); // полный результат прошлого прогона: заменяется только полным
        let state = resumable(job);
        if let Err(why) = state.as_ref().map_err(|w| w).and_then(|_| Ok::<_, &String>(())) {
            if !why.is_empty() {
                report.note(&format!("Продолжить с места остановки нельзя ({why}), распознаю сначала"));
            }
        }
        let state = state.ok();
        report.stage(STAGE_AUDIO);
        let cancel = || stop.requested();
        let read = || -> Result<_> {
            let tracks = if job.speakers { audio::tracks(rec) } else { None };
            let samples = audio::read(rec, tracks.map(|t| t[0]), &cancel)?;
            let split = match tracks { // запись диктофона с двух источников
                Some([_, mic, sys]) => Some((audio::read(rec, Some(mic), &cancel)?, audio::read(rec, Some(sys), &cancel)?)),
                None => None,
            };
            Ok((samples, split))
        };
        let (samples, split) = match read() {
            Err(e) if e.is::<audio::Cancelled>() => { // прежнее место остановки, если было, цело
                out.stopped = NOT_STARTED.into();
                return Ok(out);
            }
            r => r?,
        };
        out.audio_sec = samples.len() as f64 / SR as f64;
        report.stage(STAGE_TEXT);
        let t = Instant::now();
        let text = self.text(&samples, job, &res, stop, report, &mut out, state, had)?;
        out.text_sec = t.elapsed().as_secs_f64();
        let Some(text) = text else { return Ok(out) };
        let (txt, srt) = results::text_files(&text.segments, None);
        let write_text = || results::write(&res.path(TEXT), &txt).and_then(|_| results::write(&res.path(SRT), &srt));
        let hold = had && job.speakers; // новый текст ляжет поверх прежнего вместе с ролями
        if !hold {
            write_text()?;
        }
        if job.speakers {
            // до конца ролей место остановки хранит весь текст: «Стоп» на ролях не заставит распознавать заново
            results::write(&res.path(PARTIAL), &text.state(job).to_string())?;
            let t = Instant::now();
            let roles = match self.roles(&samples, split.as_ref(), &text, job, &res, stop, report, out.text_sec) {
                Err(e) if e.is::<Stopped>() => {
                    out.stopped = "на ролях: текст готов, при следующем запуске посчитаются только роли".into();
                    return Ok(out);
                }
                r => r?,
            };
            if hold {
                write_text()?;
            }
            match roles {
                Some(r) => {
                    results::write(&res.path(SPEAKERS), &r.text)?;
                    results::write(&res.path(AUTO), &places::json_line(&r.data))?;
                    (out.people, out.roles_sec) = (Some(r.people), Some(t.elapsed().as_secs_f64()));
                }
                None => results::write(&res.path(SPEAKERS), &format!("# {}\n\nРечи не найдено.\n", res.base()))?,
            }
            results::drop_legacy(&res);
        }
        std::fs::remove_file(res.path(PARTIAL)).ok();
        self.log(&out, job);
        Ok(out)
    }

    /// Текст записи; None – остановлено (где – в out.stopped).
    #[allow(clippy::too_many_arguments)]
    fn text(&mut self, samples: &[f32], job: &Job, res: &Res, stop: &Stop, report: &mut dyn Report, out: &mut Outcome,
            state: Option<Text>, had: bool) -> Result<Option<Text>> {
        let total = out.audio_sec;
        // текст на ходу – от GigaAM v4: другую модель просили ради другого текста
        let draft = if job.restart || job.tag != asr::TAG { None } else { live::load(&job.recording).filter(|d| !d.covered.is_empty()) };
        let mut text = match state {
            Some(t) => {
                out.resumed = true;
                report.note(&if t.next < t.spans.len() { format!("Продолжаю с {} (кусок {} из {})", ts(t.pos, false), t.next + 1, t.spans.len()) }
                             else { "Текст уже распознан до конца, остались роли".into() });
                t
            }
            None => {
                let spans = if total > 0.0 && draft.as_ref().is_some_and(|d| d.heard(0.0, total)) {
                    vec![(0.0, total)] // прослушано целиком: искать речь незачем
                } else {
                    let found = chunks::speech_spans(samples, &self.models_dir, &mut |frac| {
                        report.update(0.0, 1.0, &format!("поиск речи {:.0}%", frac * 100.0));
                        !stop.wait()
                    })?;
                    let Some(found) = found else {
                        out.stopped = NOT_STARTED.into();
                        return Ok(None);
                    };
                    chunks::group(&found, total)
                };
                report.update(0.0, total, &format!("{} / {}", ts(0.0, false), ts(total, false)));
                Text { spans, ..Default::default() }
            }
        };
        let model = self.model.as_mut().unwrap();
        match model {
            Model::Gigaam(m) => m.lang = (job.lang != "auto").then(|| job.lang.clone()),
            Model::Whisper(m) => m.start(&job.lang, text.detected.as_deref()),
        }
        while text.next < text.spans.len() {
            if stop.wait() {
                let at = format!("на {} из {}", ts(text.pos, false), ts(total, false));
                out.stopped = if had {
                    format!("{at}, прежний полный результат не тронут")
                } else {
                    let mark = format!("{STOP_MARK}{}: дальше запись пока не распознана]", ts(text.pos, false));
                    let (txt, srt) = results::text_files(&text.segments, Some((&mark, text.pos)));
                    results::write(&res.path(TEXT), &txt)?;
                    results::write(&res.path(SRT), &srt)?;
                    results::write(&res.path(PARTIAL), &text.state(job).to_string())?;
                    format!("{at}: распознанное сохранено, следующий запуск продолжит с этого места")
                };
                return Ok(None);
            }
            let (lo, hi) = text.spans[text.next];
            let segments = match draft.as_ref().and_then(|d| d.ready(&text.spans, text.next)) {
                Some(s) => {
                    out.from_live += 1;
                    s
                }
                None => match model.recognize_at(samples, lo, hi, stop)? {
                    Some(s) => s,
                    None => continue, // остановили: выйдет в начале круга, этот кусок – в следующий раз
                },
            };
            text.segments.extend(segments.into_iter().filter(|s| !s.text.is_empty()));
            (text.next, text.pos) = (text.next + 1, hi);
            if let Model::Whisper(m) = model {
                text.detected = m.lang().map(String::from);
            }
            report.update(hi, total, &format!("{} / {}", ts(hi, false), ts(total, false)));
        }
        Ok(Some(text))
    }

    #[allow(clippy::too_many_arguments)]
    fn roles(&self, samples: &[f32], split: Option<&(Vec<f32>, Vec<f32>)>, text: &Text, job: &Job, res: &Res,
             stop: &Arc<Stop>, report: &mut dyn Report, text_sec: f64) -> Result<Option<speakers::Roles>> {
        let words = text.words();
        if words.is_empty() {
            return Ok(None);
        }
        let me = places::me();
        let hints = if job.restart { vec![] } else { live::load(&job.recording).map_or(vec![], |d| d.hints) };
        let (base, media, voices) = (res.base(), results::name(&job.recording), people::load(&places::voices()));
        let ask = speakers::Ask {
            title: &base, media: &media, models: &self.models_dir, clusters: job.clusters, threshold: self.opts.threshold,
            voice_sim: self.opts.voice_sim, threads: self.opts.threads as i32, people: &job.people, voices: &voices,
            split: split.map(|s| (&s.0[..], &s.1[..], if me.is_empty() { "Я" } else { &me })), hints: &hints,
            params: json!({"asr": self.opts.asr, "model": self.opts.model, "device": self.opts.device, "names_given": false, "text_sec": text_sec.round()}),
        };
        let r = speakers::run(samples, &words, ask, report, stop)?;
        for (name, e) in r.learn.iter().filter(|l| l.0 != "Я" || me == "Я") {
            report.note(&format!("Голос {name}: {}", people::learn(name, e, false)));
        }
        Ok(Some(r))
    }

    /// Строка в журнал прогонов: по нему окно оценивает время следующего.
    fn log(&self, out: &Outcome, job: &Job) {
        if out.audio_sec <= 0.0 {
            return;
        }
        estimate::add_total(out.audio_sec);
        if out.resumed || out.from_live > 0 {
            return; // время не говорит о скорости
        }
        let mut row = json!({"date": estimate::now(), "asr": self.opts.asr, "model": self.opts.model, "device": self.opts.device, "threads": self.opts.threads,
                             "audio_sec": round(out.audio_sec, 1), "text_sec": round(out.text_sec, 1), "roles_sec": out.roles_sec.map(|v| round(v, 1))});
        if out.roles_sec.is_some() {
            row["clusters"] = json!(job.clusters);
        }
        estimate::log(&places::runs(), &row);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn job(rec: &Path) -> Job {
        Job { recording: rec.into(), clusters: -1, people: vec![], restart: false, speakers: true, tag: asr::TAG.into(), lang: "auto".into() }
    }

    #[test]
    fn a_stopped_place_is_restored_only_for_the_same_file() {
        let rec = crate::testing::folder("partial").join("В").join("В.m4a");
        results::write(&rec, "звук").unwrap();
        let word = Word { start: 0.1, end: 0.5, text: " Да.".into() };
        let text = Text { segments: vec![Segment { start: 0.1, end: 0.5, text: "Да.".into(), words: vec![word], src: Some(Src::Mic) }],
                          spans: vec![(0.0, 9.0), (9.5, 20.0)], next: 1, pos: 9.0, detected: Some("ru".into()) };
        let p = Res::of(&rec, asr::TAG).path(PARTIAL);
        results::write(&p, &text.state(&job(&rec)).to_string()).unwrap();
        assert_eq!(resumable(&job(&rec)), Ok(text.clone()));
        assert_eq!(resumable(&Job { restart: true, ..job(&rec) }), Err(String::new()));
        // место остановки – у каждой модели своё, а где язык задаётся – и у каждого языка
        let whisper = |lang: &str| Job { tag: "whisper-medium".into(), lang: lang.into(), ..job(&rec) };
        assert_eq!(resumable(&whisper("auto")), Err(String::new()));
        results::write(&Res::of(&rec, "whisper-medium").path(PARTIAL), &text.state(&whisper("ru")).to_string()).unwrap();
        assert_eq!(resumable(&whisper("ru")), Ok(text.clone()));
        assert_eq!(resumable(&whisper("en")), Err("язык был «ru», теперь «en»".into()));
        let multilingual = |lang: &str| Job { tag: "gigaam-ml-v2".into(), lang: lang.into(), ..job(&rec) };
        results::write(&Res::of(&rec, "gigaam-ml-v2").path(PARTIAL), &text.state(&multilingual("kk")).to_string()).unwrap();
        assert_eq!(resumable(&multilingual("auto")), Err("язык был «kk», теперь «auto»".into()));
        results::write(&rec, "другой звук").unwrap();
        assert_eq!(resumable(&job(&rec)), Err("файл записи изменился после остановки".into()));
    }

    #[test]
    fn a_language_stays_with_models_that_know_it() {
        let mut o = Options { lang: "tt".into(), ..Default::default() };
        let mut lang_after = |key: &str| { o.choose(models::get(key).unwrap()); o.lang.clone() };
        assert_eq!(["whisper-medium", "gigaam-ml-v2", asr::TAG, "gigaam-ml-v2"].map(&mut lang_after), ["tt", "tt", "auto", "auto"]);
        o.lang = "ja".into();
        o.choose(models::get("gigaam-ml-v2").unwrap());
        assert_eq!(o.lang, "auto");
    }

    #[test]
    fn ready_means_whole_text_and_speakers() {
        let rec = crate::testing::folder("done").join("В").join("В.m4a");
        let res = Res::of(&rec, asr::TAG);
        assert!(!done(&job(&rec)));
        results::write(&res.path(TEXT), "[00:00:00] Да.\n").unwrap();
        assert!(!done(&job(&rec)) && done(&Job { speakers: false, ..job(&rec) }));
        results::write(&res.path(SPEAKERS), "# В\n").unwrap();
        assert!(done(&job(&rec)));
        results::write(&res.path(TEXT), "[00:00:00] Да.\n[остановлено на 00:00:09: дальше запись пока не распознана]\n").unwrap();
        assert!(!done(&job(&rec)));
    }

    #[test]
    fn stop_wakes_a_paused_run() {
        let stop = Arc::new(Stop::default());
        stop.pause(true);
        let waiting = std::thread::spawn({ let s = stop.clone(); move || s.wait() });
        stop.now();
        assert!(waiting.join().unwrap() && stop.requested());
    }
}
