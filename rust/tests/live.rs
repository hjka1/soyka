//! Текст на ходу на настоящей записи, быстрее реального времени: SAYSO_HOME (с моделями) и SAYSO_TEST_RECORDING.
//! cargo test --profile quick --test live -- --ignored --nocapture
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use sayso_probe::session::{Draft, Engine, Live, Setup};
use sayso_probe::voices::Voices;
use sayso_probe::{asr, audio, cpu, models, people, places, results, speakers, Src};

fn engine() -> Arc<Mutex<Engine>> {
    let (d, threads) = (places::models().unwrap(), cpu::threads());
    cpu::pin(threads);
    Arc::new(Mutex::new(Engine { asr: asr::Recognizer::load(&models::gigaam().file(&d), "cpu", threads as i32).unwrap(), voices: speakers::extractor(&d, 2).ok(), vad: d.join("vad/silero_vad.onnx") }))
}

fn run(engine: &Arc<Mutex<Engine>>, out: &Path, sources: &[(Src, Vec<f32>)]) -> Draft {
    let voices = Arc::new(Voices::new(people::load(&places::voices()), "", 0.6));
    let live = Live::start(Setup { engine: engine.clone(), emit: Arc::new(|e| if e["kind"] == "error" { panic!("{e}") }), recording: out.into(), me: "Я".into(),
                                   call: sources.len() > 1, prior: Draft::default(), voices: Some(voices) });
    let t = Instant::now();
    for at in (0..sources[0].1.len()).step_by(1600) {
        while live.feed.waiting() > 50 {
            std::thread::sleep(Duration::from_millis(5));
        }
        for (src, x) in sources {
            let block: Vec<f32> = x[at..(at + 1600).min(x.len())].iter().flat_map(|v| [*v; 3]).collect();
            live.feed.put(*src, &block, at * 3);
        }
    }
    let d = live.close();
    println!("{}: фраз {}, {:.1} с; {}", results::name(out), d.phrases.len(), t.elapsed().as_secs_f64(), out.display());
    d
}

/// Созвон без наушников: первые 200 с микрофон слышит динамики, дальше в нём – другая речь.
fn microphone(x: &[f32]) -> Vec<f32> {
    let half = 200 * 16000;
    let echo = x[..half - 1280].iter().map(|v| v * 0.3);
    std::iter::repeat_n(0.0, 1280).chain(echo).chain(x[..x.len() - half].iter().copied()).collect()
}

#[test]
#[ignore]
fn room_and_call() {
    let x = audio::read(&PathBuf::from(std::env::var("SAYSO_TEST_RECORDING").unwrap()), None, &|| false).unwrap();
    let out = std::env::temp_dir().join(format!("sayso-live-{}", std::process::id()));
    let e = engine();
    let room = run(&e, &out.join("комната/комната.m4a"), &[(Src::Mic, x.clone())]);
    assert!(room.phrases.len() > 20 && room.covered.len() == 1);
    let call = run(&e, &out.join("созвон/созвон.m4a"), &[(Src::Mic, microphone(&x)), (Src::Sys, x)]);
    let echo = call.phrases.iter().filter(|p| p.src == Src::Mic && p.end < 199.0).count();
    println!("эхо прошло фраз: {echo}");
    assert!(echo < 5 && call.phrases.iter().any(|p| p.src == Src::Mic && p.start > 200.0));
}
