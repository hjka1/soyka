//! Разметка голосов sherpa-onnx с ходом работы, паузой и остановкой. В пакете для Rust этого нет, поэтому
//! функция с обратным вызовом берётся из библиотеки C напрямую.
use std::ffi::{c_void, CString};
use std::panic::{catch_unwind, resume_unwind, AssertUnwindSafe};
use std::path::Path;

use anyhow::{bail, Result};
use sherpa_onnx_sys as sys;

use crate::pipeline::{Stop, Stopped};
use crate::speakers::Seg;

type Callback = unsafe extern "C-unwind" fn(done: i32, total: i32, arg: *mut c_void) -> i32;
extern "C-unwind" {
    fn SherpaOnnxOfflineSpeakerDiarizationProcessWithCallback(
        sd: *const sys::OfflineSpeakerDiarization, samples: *const f32, n: i32, callback: Callback, arg: *mut c_void,
    ) -> *const sys::OfflineSpeakerDiarizationResult;
}

struct Call<'a> {
    stop: &'a Stop,
    tick: &'a mut dyn FnMut(i32, i32),
}

/// На паузе библиотека ждёт здесь. Код возврата она не смотрит, поэтому «Стоп» выходит из неё раскруткой стека,
/// как исключение у Python: объекты C++ по пути освобождаются.
unsafe extern "C-unwind" fn step(done: i32, total: i32, arg: *mut c_void) -> i32 {
    // SAFETY: arg – Call из run, живёт дольше вызова библиотеки, и больше его никто не трогает
    let c = unsafe { &mut *(arg as *mut Call) };
    if c.stop.wait() {
        resume_unwind(Box::new(Stopped));
    }
    (c.tick)(done, total);
    0
}

pub struct Job<'a> {
    pub models: &'a Path,
    pub clusters: i64, // -1 – определить
    pub threshold: f64,
    pub threads: i32,
}

/// Отрезки говорящих по порядку времени; tick(сделано, всего) – ход.
pub fn run(samples: &[f32], job: &Job, stop: &Stop, mut tick: impl FnMut(i32, i32)) -> Result<Vec<Seg>> {
    let path = |name: &str| CString::new(job.models.join("diar").join(name).to_string_lossy().into_owned());
    let (seg, emb) = (path("sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx")?, path("nemo_en_titanet_small.onnx")?);
    let threads = job.threads;
    let cpu = c"cpu".as_ptr();
    let cfg = sys::OfflineSpeakerDiarizationConfig {
        segmentation: sys::OfflineSpeakerSegmentationModelConfig {
            pyannote: sys::OfflineSpeakerSegmentationPyannoteModelConfig { model: seg.as_ptr(), window_shift_ratio: 0.1 },
            num_threads: threads, debug: 0, provider: cpu,
        },
        embedding: sys::SpeakerEmbeddingExtractorConfig { model: emb.as_ptr(), num_threads: threads, debug: 0, provider: cpu },
        clustering: sys::FastClusteringConfig { num_clusters: job.clusters as i32, threshold: job.threshold as f32, compute_confidence: 0 },
        min_duration_on: 0.3,
        min_duration_off: 0.5,
    };
    // SAFETY: строки и samples живут до конца функции; каждый полученный объект освобождается один раз
    unsafe {
        let sd = sys::SherpaOnnxCreateOfflineSpeakerDiarization(&cfg);
        if sd.is_null() {
            bail!("определение спикеров: модели не загрузились");
        }
        let mut call = Call { stop, tick: &mut tick };
        let arg = &raw mut call as *mut c_void;
        let r = match catch_unwind(AssertUnwindSafe(|| {
            SherpaOnnxOfflineSpeakerDiarizationProcessWithCallback(sd, samples.as_ptr(), samples.len() as i32, step, arg)
        })) {
            Ok(r) => r,
            Err(e) => {
                sys::SherpaOnnxDestroyOfflineSpeakerDiarization(sd);
                match e.downcast::<Stopped>() {
                    Ok(s) => return Err((*s).into()),
                    Err(e) => resume_unwind(e),
                }
            }
        };
        let mut out = vec![];
        if !r.is_null() {
            let n = sys::SherpaOnnxOfflineSpeakerDiarizationResultGetNumSegments(r).max(0) as usize;
            let p = sys::SherpaOnnxOfflineSpeakerDiarizationResultSortByStartTime(r);
            if !p.is_null() {
                out = std::slice::from_raw_parts(p, n).iter()
                    .map(|s| Seg { start: s.start as f64, end: s.end as f64, spk: s.speaker as usize }).collect();
                sys::SherpaOnnxOfflineSpeakerDiarizationDestroySegment(p);
            }
            sys::SherpaOnnxOfflineSpeakerDiarizationDestroyResult(r);
        }
        sys::SherpaOnnxDestroyOfflineSpeakerDiarization(sd);
        Ok(out)
    }
}
