//! Кто говорит (speakers.py): разметка голосов, слова -> реплики, имена, файлы «– спикеры.txt» и .auto.json.
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;

use anyhow::{Context, Result};
use serde_json::{json, Value};
use sherpa_onnx::{SpeakerEmbeddingExtractor, SpeakerEmbeddingExtractorConfig};

use crate::live::Hint;
use crate::people::{dot, same_name, Voices};
use crate::pipeline::{Report, Stop, Stopped};
use crate::{clip, diarizer, first_max, round, Src, Word, SR};

const EMB_MAX_SEC: f64 = 60.0; // TitaNet не принимает вход длиннее ~2 минут
const MIN_TOTAL: f64 = 15.0; // меньше речи – «призрак»: уходит к ближайшему голосу
const SAME: f32 = 0.8; // сходство крупных голосов, при котором это один человек
const FRAME: f64 = 0.05; // шаг сравнения громкости дорожек
const ME_SPEECH: f64 = 10.0; // столько речи в микрофоне – и голос пользователя пополняет его образцы
pub const STAGE_DIAR: &str = "Разметка голосов";
pub const STAGE_MERGE: &str = "Уточнение голосов";

#[derive(Debug, Clone, PartialEq)]
pub struct Seg {
    pub start: f64,
    pub end: f64,
    pub spk: usize,
}

#[derive(Debug, Clone)]
pub struct Said {
    pub word: Word,
    pub spk: usize,
    pub sure: bool,
}

#[derive(Debug, Clone)]
pub struct Turn {
    pub spk: usize,
    pub start: f64,
    pub end: f64,
    pub words: Vec<Said>,
}

/// Что известно о записи до разметки.
pub struct Ask<'a> {
    pub title: &'a str,
    pub media: &'a str,
    pub models: &'a Path,
    pub clusters: i64, // участников; -1 – определить
    pub threshold: f64,
    pub voice_sim: f64,
    pub threads: i32,
    pub people: &'a [String], // кто на записи (отмечены в окне)
    pub voices: &'a Voices,
    pub split: Option<(&'a [f32], &'a [f32], &'a str)>, // микрофон, звук компьютера, имя пользователя
    pub hints: &'a [Hint],
    pub params: Value,
}

pub struct Roles {
    pub text: String, // «– спикеры.txt»
    pub data: Value,  // .auto.json
    pub people: usize,
    pub named: BTreeMap<usize, String>, // узнаны по голосу или названы на ходу
    pub learn: Vec<(String, Vec<f32>)>, // чьи голоса пополнить
}

/// Этапы ролей: число людей известно – без уточнения; один человек – без этапов.
pub fn stages(clusters: i64) -> Vec<String> {
    match clusters {
        1 => vec![],
        n if n > 0 => vec![STAGE_DIAR.into()],
        _ => vec![STAGE_DIAR.into(), STAGE_MERGE.into()],
    }
}

/// Человек без имени: «Спикер 2», в английской программе – «Speaker 2».
pub fn nameless(n: usize) -> String {
    format!("{} {n}", crate::places::word("Спикер", "Speaker"))
}

/// «Спикер 2» или «Speaker 2» – имени ещё нет.
pub fn generic(name: &str) -> bool {
    name.strip_prefix("Спикер ").or_else(|| name.strip_prefix("Speaker ")).is_some_and(|n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
}

// ---------------------------------------------------------------- голос -> вектор

pub fn extractor(models: &Path, threads: i32) -> Result<SpeakerEmbeddingExtractor> {
    let model = models.join("diar").join("nemo_en_titanet_small.onnx").to_string_lossy().into_owned();
    SpeakerEmbeddingExtractor::create(&SpeakerEmbeddingExtractorConfig { model: Some(model), num_threads: threads, ..Default::default() })
        .context("модель голосов не загрузилась")
}

pub fn embed(ext: &SpeakerEmbeddingExtractor, samples: &[f32]) -> Result<Vec<f32>> {
    let st = ext.create_stream().context("голос: поток не создан")?;
    st.accept_waveform(SR as i32, samples);
    st.input_finished();
    let e = ext.compute(&st).context("голос: отпечаток не посчитан")?;
    let norm = dot(&e, &e).sqrt() + 1e-9;
    Ok(e.into_iter().map(|v| v / norm).collect())
}

/// Один вектор по отрезкам: самые длинные сначала, не больше минуты. None – речи меньше секунды.
pub fn span_embedding(ext: &SpeakerEmbeddingExtractor, samples: &[f32], mut spans: Vec<(f64, f64)>) -> Result<Option<Vec<f32>>> {
    spans.sort_by(|a, b| (a.0 - a.1).total_cmp(&(b.0 - b.1)));
    let (mut sound, mut acc) = (vec![], 0.0);
    for (a, b) in spans {
        if b - a < 0.2 {
            continue;
        }
        let b = b.min(a + EMB_MAX_SEC - acc + 1.0);
        sound.extend_from_slice(clip(samples, a, b));
        acc += b - a;
        if acc > EMB_MAX_SEC {
            break;
        }
    }
    if acc >= 1.0 { embed(ext, &sound).map(Some) } else { Ok(None) }
}

fn spans_of(segs: &[Seg], spk: usize) -> Vec<(f64, f64)> {
    segs.iter().filter(|s| s.spk == spk).map(|s| (s.start, s.end)).collect()
}

/// Говорящий -> имя по лучшему сходству; каждое имя и каждый говорящий – один раз.
fn match_profiles(refs: &[(usize, Vec<f32>)], voices: &Voices, min_sim: f64) -> BTreeMap<usize, String> {
    let mut all: Vec<(f32, usize, &str)> = vec![];
    for (k, e) in refs {
        all.extend(voices.iter().map(|(name, rows)| (rows.iter().map(|r| dot(r, e)).fold(f32::MIN, f32::max), *k, name.as_str())));
    }
    all.sort_by(|a, b| b.0.total_cmp(&a.0).then(b.1.cmp(&a.1)).then(b.2.cmp(a.2)));
    let mut out = BTreeMap::new();
    for (score, k, name) in all {
        if score as f64 >= min_sim && !out.contains_key(&k) && !out.values().any(|n| n == name) {
            out.insert(k, name.to_string());
        }
    }
    out
}

// ---------------------------------------------------------------- разметка

/// Что ролям нужно от моделей; в тестах – поддельное.
pub(crate) trait Ear {
    /// Отрезки речи с номерами говорящих; clusters – сколько их (-1 – определить).
    fn diarize(&mut self, samples: &[f32], ask: &Ask, clusters: i64, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Vec<Seg>>;
    /// Отпечаток голоса по отрезкам; None – речи мало.
    fn print(&mut self, samples: &[f32], spans: Vec<(f64, f64)>, ask: &Ask) -> Result<Option<Vec<f32>>>;
}

/// Настоящие модели; голосовая загружается, только если понадобится, одна на всё.
struct Models(Option<SpeakerEmbeddingExtractor>);

impl Ear for Models {
    fn diarize(&mut self, samples: &[f32], ask: &Ask, clusters: i64, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Vec<Seg>> {
        diarize(samples, ask, clusters, report, stop)
    }
    fn print(&mut self, samples: &[f32], spans: Vec<(f64, f64)>, ask: &Ask) -> Result<Option<Vec<f32>>> {
        if self.0.is_none() {
            self.0 = Some(extractor(ask.models, ask.threads)?);
        }
        span_embedding(self.0.as_ref().unwrap(), samples, spans)
    }
}

/// clusters – столько голосов в samples (-1 – определить).
fn diarize(samples: &[f32], ask: &Ask, clusters: i64, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Vec<Seg>> {
    report.stage(STAGE_DIAR);
    let job = diarizer::Job { models: ask.models, clusters, threshold: ask.threshold, threads: ask.threads };
    let mut segs = diarizer::run(samples, &job, stop, |done, total| {
        report.update(done as f64, total as f64, &format!("фрагменты {done} / {total}"));
    })?;
    if clusters < 0 {
        report.stage(STAGE_MERGE);
        merge_clusters(&mut segs, samples, ask, report, stop)?;
    }
    renumber(&mut segs);
    Ok(segs)
}

/// Номера по порядку появления; сначала считаются реплики от секунды, чтобы обрывок никого не выдвигал вперёд.
pub fn renumber(segs: &mut [Seg]) {
    let mut by_time: Vec<&Seg> = segs.iter().collect();
    by_time.sort_by(|a, b| a.start.total_cmp(&b.start));
    let mut order: Vec<usize> = vec![];
    for min in [1.0, f64::MIN] {
        for s in &by_time {
            if s.end - s.start >= min && !order.contains(&s.spk) {
                order.push(s.spk);
            }
        }
    }
    for s in segs {
        s.spk = order.iter().position(|&k| k == s.spk).unwrap();
    }
}

fn merge_clusters(segs: &mut [Seg], samples: &[f32], ask: &Ask, report: &mut dyn Report, stop: &Stop) -> Result<()> {
    let mut big: Vec<(usize, f64)> = vec![]; // говорящий, секунд речи
    for s in segs.iter() {
        match big.iter_mut().find(|b| b.0 == s.spk) {
            Some(b) => b.1 += s.end - s.start,
            None => big.push((s.spk, s.end - s.start)),
        }
    }
    big.retain(|b| b.1 >= MIN_TOTAL);
    if big.is_empty() {
        return Ok(());
    }
    let ext = extractor(ask.models, ask.threads)?;
    let voice = |segs: &[Seg], k| span_embedding(&ext, samples, spans_of(segs, k))?.context("голос без речи");
    let mut refs = big.iter().map(|b| voice(segs, b.0)).collect::<Result<Vec<_>>>()?;
    while big.len() > 1 { // похожие крупные голоса – один человек
        let mut best = (f32::MIN, 0, 0);
        for i in 0..big.len() {
            for j in i + 1..big.len() {
                let score = dot(&refs[i], &refs[j]);
                if score > best.0 {
                    best = (score, i, j);
                }
            }
        }
        if best.0 < SAME {
            break;
        }
        let (keep, gone) = if big[best.1].1 >= big[best.2].1 { (best.1, best.2) } else { (best.2, best.1) };
        for s in segs.iter_mut().filter(|s| s.spk == big[gone].0) {
            s.spk = big[keep].0;
        }
        big[keep].1 += big[gone].1;
        refs[keep] = voice(segs, big[keep].0)?;
        big.remove(gone);
        refs.remove(gone);
    }
    // призраки – ближайшему голосу, совсем короткие – ближайшему по времени
    let known = |s: &Seg| big.iter().any(|b| b.0 == s.spk);
    let sure: Vec<Seg> = segs.iter().filter(|s| known(s)).cloned().collect();
    let total = segs.len() - sure.len();
    for (i, s) in segs.iter_mut().filter(|s| !known(s)).enumerate() {
        if stop.wait() {
            return Err(Stopped.into());
        }
        report.update(i as f64 + 1.0, total as f64, &format!("короткие реплики {} / {total}", i + 1));
        s.spk = if s.end - s.start >= 0.2 {
            let e = embed(&ext, clip(samples, s.start, s.end))?;
            big[first_max(refs.iter().map(|r| dot(&e, r) as f64))].0
        } else {
            sure[first_max(sure.iter().map(|x| -(x.start - s.start).abs().min((x.end - s.end).abs())))].spk
        };
    }
    Ok(())
}

// ---------------------------------------------------------------- запись диктофона: микрофон и звук компьютера

fn rms(x: &[f32]) -> Vec<f64> {
    x.chunks_exact((FRAME * SR as f64) as usize).map(|c| (c.iter().map(|v| (v * v) as f64).sum::<f64>() / c.len() as f64).sqrt()).collect()
}

/// В дорожке есть заметный звук хотя бы 3 секунды: звук компьютера не молчал всю запись.
fn has_speech(x: &[f32]) -> bool {
    rms(x).iter().filter(|v| **v > 0.005).count() as f64 * FRAME >= 3.0
}

/// Процентиль с линейной интерполяцией, как в numpy.
fn percentile(v: &[f64], q: f64) -> f64 {
    let mut v = v.to_vec();
    v.sort_by(f64::total_cmp);
    let at = (v.len() - 1) as f64 * q / 100.0;
    let (lo, hi) = (v[at.floor() as usize], v[at.ceil() as usize]);
    lo + (hi - lo) * at.fract()
}

/// Какие слова сказаны в микрофон, а не пришли из динамиков: в микрофоне звук, а в динамиках тишина, или микрофон
/// намного громче, чем объясняет эхо (насколько тише в нём слышны динамики, видно по самой записи).
fn mic_words(words: &[(Word, Option<Src>)], mic: &[f32], sys: &[f32]) -> Vec<bool> {
    let known = |w: &(Word, Option<Src>)| w.1.map(|s| s == Src::Mic);
    let (m, s) = (rms(mic), rms(sys));
    let n = m.len().min(s.len());
    if n == 0 || words.iter().all(|w| w.1.is_some()) {
        return words.iter().map(|w| known(w) == Some(true)).collect();
    }
    let (m, s) = (&m[..n], &s[..n]);
    let (floor_m, floor_s) = ((3.0 * percentile(m, 10.0)).max(1e-3), (3.0 * percentile(s, 10.0)).max(1e-3));
    let echoes: Vec<f64> = (0..n).filter(|&i| s[i] > floor_s).map(|i| m[i] / s[i]).collect();
    let echo = if echoes.len() >= 20 { percentile(&echoes, 50.0) } else { 0.0 };
    let me: Vec<bool> = (0..n).map(|i| m[i] > floor_m && (s[i] <= floor_s || m[i] > 3.0 * echo * s[i] + floor_m)).collect();
    words.iter().map(|w| known(w).unwrap_or_else(|| {
        let a = ((w.0.start / FRAME) as usize).min(n);
        let b = ((w.0.end / FRAME).ceil() as usize).max(a + 1).min(n);
        a < b && me[a..b].iter().filter(|x| **x).count() * 2 >= b - a
    })).collect()
}

/// Отрезки одного человека по его словам, без тишины.
fn segs_of(words: impl Iterator<Item = Word>, spk: usize) -> Vec<Seg> {
    let said = words.map(|word| Said { word, spk, sure: true }).collect();
    to_turns(said).into_iter().map(|t| Seg { start: t.start, end: t.end, spk }).collect()
}

/// Запись с двух источников -> (отрезки, номер пользователя, слова с говорящими). Микрофон – пользователь, остальные
/// размечаются по голосу только в звуке компьютера: там чистые голоса собеседников.
fn split_segments(words: &[(Word, Option<Src>)], mic: &[f32], sys: &[f32], ask: &Ask, ear: &mut dyn Ear, report: &mut dyn Report,
                  stop: &Arc<Stop>) -> Result<(Vec<Seg>, Option<usize>, Vec<Said>)> {
    let mut mine = mic_words(words, mic, sys);
    let of = |mine: &[bool], me: bool| words.iter().zip(mine).filter(|(_, m)| **m == me).map(|(w, _)| w.0.clone()).collect::<Vec<_>>();
    let mut me_segs = segs_of(of(&mine, true).into_iter(), 0);
    let rest = of(&mine, false);
    let others = if ask.clusters > 0 { ask.clusters - 1 } else { -1 };
    let mut other = vec![];
    if !rest.is_empty() && others == 0 { // один участник, а слова из динамиков есть: всё равно его
        me_segs = segs_of(words.iter().map(|w| w.0.clone()), 0);
    } else if !rest.is_empty() {
        if others != 1 {
            other = ear.diarize(sys, ask, others, report, stop)?;
            other.iter_mut().for_each(|s| s.spk += 1);
        }
        if other.is_empty() { // собеседник один, или разметка ничего не нашла
            other = segs_of(rest.iter().cloned(), 1);
        }
    }
    if other.is_empty() {
        mine = vec![true; words.len()];
    }
    // слова собеседника – только собеседникам: «ближайший отрезок» не должен отдать их пользователю
    let mut theirs = assign_words(&of(&mine, false), &other).into_iter();
    let mut said: Vec<Said> = words.iter().zip(&mine)
        .map(|(w, me)| if *me { Said { word: w.0.clone(), spk: 0, sure: true } } else { theirs.next().unwrap() }).collect();
    let has_me = !me_segs.is_empty();
    let mut segs = [me_segs, other].concat();
    // номера подряд по первому появлению
    let mut by_time: Vec<&Seg> = segs.iter().collect();
    by_time.sort_by(|a, b| a.start.total_cmp(&b.start));
    let mut order: Vec<usize> = vec![];
    for s in by_time {
        if !order.contains(&s.spk) {
            order.push(s.spk);
        }
    }
    let new = |k: usize| order.iter().position(|&x| x == k).unwrap_or(0);
    segs.iter_mut().for_each(|s| s.spk = new(s.spk));
    said.iter_mut().for_each(|w| w.spk = new(w.spk));
    Ok((segs, has_me.then(|| new(0)), said))
}

// ---------------------------------------------------------------- имена

fn overlap(a: (f64, f64), b: (f64, f64)) -> f64 {
    (a.1.min(b.1) - a.0.max(b.0)).max(0.0)
}

/// Имена с ходу -> говорящим: имя – тому, с кем больше всего пересекается по времени, если это больше половины его
/// подписанного времени; каждое имя – одному. -> номер: (имя, дал ли его пользователь).
fn hint_names(segs: &[Seg], hints: &[&Hint], skip: Option<usize>) -> BTreeMap<usize, (String, bool)> {
    let mut by: Vec<(usize, &str, f64)> = vec![];
    for s in segs.iter().filter(|s| Some(s.spk) != skip) {
        for h in hints {
            let o = overlap((s.start, s.end), (h.0, h.1));
            if o > 0.0 {
                match by.iter_mut().find(|x| x.0 == s.spk && x.1 == h.2) {
                    Some(x) => x.2 += o,
                    None => by.push((s.spk, &h.2, o)),
                }
            }
        }
    }
    let total = |k: usize| by.iter().filter(|x| x.0 == k).map(|x| x.2).sum::<f64>();
    let mut best = by.clone();
    best.sort_by(|a, b| b.2.total_cmp(&a.2));
    let mut out = BTreeMap::<usize, (String, bool)>::new();
    for (k, name, o) in best {
        if !out.contains_key(&k) && !out.values().any(|n| n.0 == name) && o >= 0.5 * total(k) {
            out.insert(k, (name.into(), hints.iter().any(|h| h.2 == name && h.3)));
        }
    }
    out
}

pub fn label(names: &[String], k: usize) -> String {
    names.get(k).filter(|n| !n.is_empty()).cloned().unwrap_or_else(|| nameless(k + 1))
}

// ---------------------------------------------------------------- слова -> реплики

/// Слово – тому, с чьими отрезками оно больше пересекается; вне отрезков – ближайшему. Одиночное чужое слово
/// между словами одного человека – ошибка границы.
pub fn assign_words(words: &[Word], segs: &[Seg]) -> Vec<Said> {
    let mut out: Vec<Said> = words.iter().map(|w| {
        let mut score: Vec<(usize, f64)> = vec![];
        for s in segs {
            let o = overlap((w.start, w.end), (s.start, s.end));
            if o > 0.0 {
                match score.iter_mut().find(|x| x.0 == s.spk) {
                    Some(x) => x.1 += o,
                    None => score.push((s.spk, o)),
                }
            }
        }
        let (spk, sure) = if !score.is_empty() {
            (score[first_max(score.iter().map(|x| x.1))].0, score.len() == 1)
        } else if segs.is_empty() {
            (0, false)
        } else {
            let mid = (w.start + w.end) / 2.0;
            (segs[first_max(segs.iter().map(|s| -(s.start - mid).abs().min((s.end - mid).abs())))].spk, false)
        };
        Said { word: w.clone(), spk, sure }
    }).collect();
    if segs.is_empty() {
        return out;
    }
    for i in 1..out.len().saturating_sub(1) {
        if out[i - 1].spk == out[i + 1].spk && out[i].spk != out[i - 1].spk {
            (out[i].spk, out[i].sure) = (out[i - 1].spk, false);
        }
    }
    out
}

pub fn to_turns(words: Vec<Said>) -> Vec<Turn> {
    let mut turns: Vec<Turn> = vec![];
    for w in words {
        match turns.last_mut() {
            Some(t) if t.spk == w.spk && w.word.start - t.end <= 1.0 => {
                t.end = w.word.end;
                t.words.push(w);
            }
            _ => turns.push(Turn { spk: w.spk, start: w.word.start, end: w.word.end, words: vec![w] }),
        }
    }
    turns
}

// ---------------------------------------------------------------- файлы

fn ts(s: f64) -> String {
    let s = s as u64;
    format!("{:02}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
}

/// Текст «– спикеры.txt»: кто сколько говорил, потом реплики.
pub fn render(turns: &[Turn], names: &[String], title: &str) -> String {
    let mut total = BTreeMap::<usize, f64>::new();
    for t in turns {
        *total.entry(t.spk).or_default() += t.end - t.start;
    }
    let mut out = vec![format!("# {title}"), String::new()];
    out.extend(total.iter().map(|(&k, &sec)| format!("- {}: {} речи", label(names, k), ts(sec))));
    out.push(String::new());
    out.extend(turns.iter().map(|t| {
        let text: String = t.words.iter().map(|w| w.word.text.as_str()).collect();
        format!("[{}] {}: {}", ts(t.start), label(names, t.spk), text.trim())
    }));
    out.join("\n") + "\n"
}

fn export(turns: &[Turn], names: &[String], title: &str, media: &str, params: Value) -> Value {
    let n = turns.iter().map(|t| t.spk + 1).max().unwrap_or(0).max(names.len()).max(1);
    let r2 = |v| round(v, 2);
    let turns: Vec<Value> = turns.iter().map(|t| json!({
        "spk": t.spk, "start": r2(t.start), "end": r2(t.end), "note": "",
        "words": t.words.iter().map(|w| json!({"w": w.word.text, "s": r2(w.word.start), "e": r2(w.word.end), "sure": w.sure}))
            .collect::<Vec<_>>(),
    })).collect();
    json!({"title": title, "media": media, "version": 1, "params": params,
           "speakers": (0..n).map(|k| json!({"name": label(names, k)})).collect::<Vec<_>>(), "turns": turns, "stem": title})
}

/// Обратно из правок: реплики и имена.
pub fn import(data: &Value) -> Option<(Vec<Turn>, Vec<String>)> {
    let mut turns = vec![];
    for t in data["turns"].as_array()? {
        let words = t["words"].as_array()?.iter().map(|w| Some(Said {
            word: Word { start: w["s"].as_f64()?, end: w["e"].as_f64()?, text: w["w"].as_str()?.into() },
            spk: t["spk"].as_u64()? as usize, sure: w["sure"] != false,
        })).collect::<Option<Vec<_>>>()?;
        if let (Some(a), Some(b)) = (words.first(), words.last()) {
            turns.push(Turn { spk: a.spk, start: a.word.start, end: b.word.end, words });
        }
    }
    let names = data["speakers"].as_array()?.iter().map(|s| Some(s["name"].as_str()?.trim().to_string())).collect::<Option<Vec<_>>>()?;
    Some((turns, names))
}

pub fn run(samples: &[f32], words: &[(Word, Option<Src>)], ask: Ask, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Roles> {
    run_with(&mut Models(None), samples, words, ask, report, stop)
}

pub(crate) fn run_with(ear: &mut dyn Ear, samples: &[f32], words: &[(Word, Option<Src>)], mut ask: Ask, report: &mut dyn Report, stop: &Arc<Stop>) -> Result<Roles> {
    let t0 = std::time::Instant::now();
    if ask.split.is_some_and(|s| !has_speech(s.1)) { // динамики молчали (встреча в комнате): обычная разметка
        ask.split = None;
    }
    let plain: Vec<Word> = words.iter().map(|w| w.0.clone()).collect();
    let (mut segs, me_id, said) = match ask.split {
        Some((mic, sys, _)) => {
            let (segs, me, said) = split_segments(words, mic, sys, &ask, ear, report, stop)?;
            (segs, me, Some(said))
        }
        None if ask.clusters == 1 => (vec![], None, None),
        None => (ear.diarize(samples, &ask, ask.clusters, report, stop)?, None, None),
    };
    if segs.is_empty() { // один человек, или разметке не за что зацепиться: вся речь – его
        segs = segs_of(plain.iter().cloned(), 0);
    }
    let diar_sec = t0.elapsed().as_secs_f64();
    let n = segs.iter().map(|s| s.spk + 1).max().unwrap_or(0); // номера подряд
    let (voice, me): (&[f32], &str) = ask.split.map_or((samples, ""), |s| (s.1, s.2)); // где сравнивать голоса с сохранёнными
    let marked = |name: &str| ask.people.iter().any(|p| same_name(p, name));
    let mut names: Vec<String> = vec![];
    let mut profiles: Voices = ask.voices.iter().filter(|v| (ask.people.is_empty() || marked(&v.0)) && !same_name(&v.0, me)).cloned().collect();
    if ask.clusters == 1 && ask.people.len() == 1 && ask.split.is_none() && !ask.voices.iter().any(|v| marked(&v.0)) {
        names = ask.people.to_vec(); // голоса нет – сверить не с чем
        profiles.clear();
    }
    let hints: Vec<&Hint> = ask.hints.iter().filter(|h| !same_name(&h.2, me)).collect();
    let mut voices_of = |sound: &[f32], keys: &[usize]| -> Result<Vec<(usize, Vec<f32>)>> {
        let mut one = |&k: &usize| Ok(ear.print(sound, spans_of(&segs, k), &ask)?.map(|e| (k, e)));
        keys.iter().filter_map(|k| one(k).transpose()).collect()
    };
    let (mut named, mut learn) = (BTreeMap::new(), vec![]);
    if let (Some(k), Some((mic, ..))) = (me_id, ask.split) {
        if spans_of(&segs, k).iter().map(|s| s.1 - s.0).sum::<f64>() >= ME_SPEECH {
            learn.extend(voices_of(mic, &[k])?.into_iter().map(|(_, e)| (me.to_string(), e)));
        }
    }
    if !profiles.is_empty() {
        let keys: Vec<usize> = (0..n).filter(|k| Some(*k) != me_id).collect();
        named = match_profiles(&voices_of(voice, &keys)?, &profiles, ask.voice_sim);
        names = (0..n).map(|k| named.get(&k).cloned().unwrap_or_else(|| label(&[], k))).collect();
    }
    if !hints.is_empty() {
        names = (0..n).map(|k| label(&names, k)).collect();
        let by = hint_names(&segs, &hints, me_id);
        for (&k, (name, _)) in &by {
            for k2 in (0..n).filter(|k2| *k2 != k && !by.contains_key(k2)) {
                if names[k2] == *name { // то же имя по сохранённому голосу у другого – уступает подсказке
                    names[k2] = label(&[], k2);
                    named.remove(&k2);
                }
            }
            names[k] = name.clone();
            named.insert(k, name.clone());
        }
        let users: Vec<usize> = by.iter().filter(|(_, v)| v.1).map(|(k, _)| *k).collect();
        if !users.is_empty() {
            learn.extend(voices_of(voice, &users)?.into_iter().map(|(k, e)| (by[&k].0.clone(), e)));
        }
    }
    if let Some(id) = me_id { // пользователь – по имени, собеседники без имени – «Спикер 1, 2…» подряд, без него
        let mut other = 0;
        names = (0..n).map(|k| {
            if k == id {
                return me.to_string();
            }
            other += 1;
            named.get(&k).cloned().unwrap_or_else(|| label(&[], other - 1))
        }).collect();
        named.remove(&id);
    }
    let turns = to_turns(said.unwrap_or_else(|| assign_words(&plain, &segs)));
    let more = json!({"threshold": ask.threshold, "clusters": ask.clusters, "voice_sim": ask.voice_sim, "threads": ask.threads,
                      "people": ask.people, "split": ask.split.is_some(), "hints": hints.len(),
                      "audio_sec": round(samples.len() as f64 / SR as f64, 1), "diar_sec": round(diar_sec, 1)});
    let mut params = ask.params;
    params.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
    Ok(Roles { text: render(&turns, &names, ask.title), data: export(&turns, &names, ask.title, ask.media, params), people: n, named, learn })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seg(start: f64, end: f64, spk: usize) -> Seg {
        Seg { start, end, spk }
    }

    fn words(ws: &[(f64, f64, &str)]) -> Vec<Word> {
        ws.iter().map(|&(start, end, t)| Word { start, end, text: format!(" {t}") }).collect()
    }

    fn who(said: &[Said]) -> Vec<(usize, bool)> {
        said.iter().map(|w| (w.spk, w.sure)).collect()
    }

    #[test]
    fn words_go_to_the_larger_overlap_and_a_stray_one_is_fixed() {
        let ws = words(&[(0.1, 0.5, "a"), (0.6, 1.0, "b"), (1.9, 2.3, "c"), (2.5, 3.0, "d"), (3.1, 3.5, "e")]);
        let got = assign_words(&ws, &[seg(0.0, 2.0, 0), seg(2.0, 4.0, 1)]);
        assert_eq!(who(&got), [(0, true), (0, true), (1, false), (1, true), (1, true)]);
        let ws = words(&[(0.1, 0.5, "a"), (0.6, 1.0, "b"), (1.1, 1.5, "c")]);
        let got = assign_words(&ws, &[seg(0.0, 0.55, 0), seg(0.55, 1.05, 1), seg(1.05, 3.0, 0)]);
        assert_eq!(who(&got), [(0, true), (0, false), (0, true)]);
        let got = assign_words(&words(&[(4.6, 4.8, "x")]), &[seg(0.0, 1.0, 0), seg(5.0, 6.0, 1)]); // вне речи – ближайшему
        assert_eq!(who(&got), [(1, false)]);
    }

    #[test]
    fn a_pause_or_another_person_starts_a_turn() {
        let said = |start, end, spk| Said { word: Word { start, end, text: " a".into() }, spk, sure: true };
        let turns = to_turns(vec![said(0.0, 1.0, 0), said(1.5, 2.0, 0), said(3.5, 4.0, 0), said(4.0, 5.0, 1)]);
        assert_eq!(turns.iter().map(|t| (t.spk, t.words.len(), t.end)).collect::<Vec<_>>(), [(0, 2, 2.0), (0, 1, 4.0), (1, 1, 5.0)]);
    }

    #[test]
    fn numbers_follow_the_first_long_turn() {
        let mut s = [seg(0.0, 0.4, 7), seg(1.0, 5.0, 3), seg(6.0, 9.0, 7)];
        renumber(&mut s);
        assert_eq!(s.map(|s| s.spk), [1, 0, 1]);
    }

    #[test]
    fn a_name_goes_to_one_person_only() {
        let refs = [(0, vec![1.0, 0.0]), (1, vec![0.9, 0.1]), (2, vec![0.0, 1.0])];
        let voices = vec![("Анна".to_string(), vec![vec![1.0, 0.0]]), ("Вера".to_string(), vec![vec![0.0, 1.0], vec![0.1, 0.9]])];
        assert_eq!(match_profiles(&refs, &voices, 0.6), BTreeMap::from([(0, "Анна".into()), (2, "Вера".into())]));
        assert!(match_profiles(&[(0, vec![0.7, 0.7])], &voices, 0.8).is_empty());
        let hints = [(0.0, 5.0, "Анна".to_string(), true), (5.0, 9.0, "Вера".to_string(), false), (9.0, 10.0, "Анна".to_string(), false)];
        let by = hint_names(&[seg(0.0, 5.0, 0), seg(5.0, 10.0, 1), seg(20.0, 21.0, 2)], &hints.iter().collect::<Vec<_>>(), None);
        assert_eq!(by, BTreeMap::from([(0, ("Анна".into(), true)), (1, ("Вера".into(), false))]));
    }

    #[test]
    fn microphone_words_are_the_users_even_with_echo() {
        let tone = |loud: &[(f64, f64, f32)]| -> Vec<f32> {
            (0..SR * 10).map(|i| { let t = i as f64 / SR as f64; let a = loud.iter().find(|l| l.0 <= t && t < l.1).map_or(0.0001, |l| l.2); if i % 2 == 0 { a } else { -a } }).collect()
        };
        // собеседник 0–4 с (в микрофоне – эхом), пользователь 5–6 с и поверх собеседника 8–9 с
        let (sys, mic) = (tone(&[(0.0, 4.0, 0.2), (7.0, 10.0, 0.2)]), tone(&[(0.0, 4.0, 0.02), (5.0, 6.0, 0.2), (7.0, 8.0, 0.02), (8.0, 9.0, 0.3), (9.0, 10.0, 0.02)]));
        let ws: Vec<_> = words(&[(1.0, 1.5, "их"), (5.1, 5.6, "мое"), (8.2, 8.7, "мое"), (9.2, 9.7, "их")]).into_iter().map(|w| (w, None)).collect();
        assert_eq!(mic_words(&ws, &mic, &sys), [false, true, true, false]);
        assert!(has_speech(&sys) && !has_speech(&tone(&[])));
    }

    #[test]
    fn edits_come_back_as_turns() {
        let t = vec![Turn { spk: 0, start: 0.0, end: 1.0, words: vec![Said { word: Word { start: 0.0, end: 1.0, text: " Да".into() }, spk: 0, sure: false }] }];
        let (turns, names) = import(&export(&t, &["Анна".into()], "В", "В.m4a", json!({}))).unwrap();
        assert_eq!(render(&turns, &names, "В"), "# В\n\n- Анна: 00:00:01 речи\n\n[00:00:00] Анна: Да\n");
        assert!(!turns[0].words[0].sure && generic("Спикер 12") && generic("Speaker 2") && !generic("Спикер А"));
    }
}
