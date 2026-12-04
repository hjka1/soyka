# Changelog

## Unreleased

- GigaAM models: `--asr gigaam-v4-rnnt`, `gigaam-v4-ctc` (Russian and English) and `gigaam-ml-v2` (21 languages), INT8 ONNX on onnxruntime, downloaded on first use. Text comes with punctuation, capitals and digits. Long recordings are cut at the longest pauses (Silero VAD) into pieces up to 25 s. Word times: CTC from the frame of each letter; RNN-T by repeating the model's greedy search in numpy with the weights of its own graph, which gives the frame of every token and is checked token for token against the graph. About 6 times faster than Whisper medium on CPU on a test clip.
- Model downloads go straight to the file URL, pinned to a commit: resume from `<file>.part` after a break, reconnect when the connection stalls for 30 s, sha256 of every file checked against the build's own `manifest.json` or `SHA256SUMS`. The `huggingface_hub` downloader stalled twice without an error halfway through the 800 MB Multilingual encoder.
- Recognition is a separate layer, `asr/`: every model returns the same segments and timed words, and roles, intonation and files no longer depend on which model produced them. Whisper is the first model there, with unchanged settings and output. `--asr` picks the model, `--device` the device (`cpu`, or `cuda` for Whisper).
- Results of models other than Whisper are named `<recording>.<model>.txt`, `.speakers.txt` and so on, so runs of different models sit side by side. The review page saves `.review.json` under the same name, and `apply_review` given a recording finds the corrections of any model.
- Progress for every stage: audio, text, speaker segmentation, voice merge, intonation. The terminal shows the share done, time spent and a rough time left; when output goes to a log instead of a terminal, a plain line is printed once a minute so the log stays readable.
- `<recording>.progress.txt` next to the recording mirrors the same status and refreshes every few seconds, so a long run started in the background can be followed from an editor. At the end it lists each stage's time, or names the stage where the run failed.

## 0.1.0 (2026-11-03)

First public release. Everything was built and measured on one machine (Windows 11, Ryzen 7 5800H, 8 cores, no GPU) on Russian meeting recordings; reports from other machines and languages are the next step.

- Transcription with faster-whisper (CTranslate2 int8, CPU), `.txt` and `.srt` with timestamps.
- `--speakers`: who spoke when through sherpa-onnx (pyannote-segmentation-3.0 int8 + TitaNet-small embeddings), with automatic speaker count: cluster at a high threshold, merge near-identical voices, give short "ghost" clusters to the nearest voice. Words get speakers by largest time overlap. Output `.speakers.txt`.
- Intonation per turn through SwiftF0: pitch in semitones from the speaker's own median, final-300-ms slope → contour (rise, fall, level), loudness z-score, pauses. Output `.prosody.md`.
- `.review.html`: a self-contained page for a human operator. Rename people, reassign, split (right-click a word), merge and delete turns, edit words, fix contours, flag turns, listen to any turn from the recording next to the page. Edits autosave in the browser; "Save .review.json" writes the corrected transcript.
- `apply_review.py`: rebuilds the outputs from the operator's file, stores voice profiles under real names in `voices/` (used to label people on later recordings without `--names`), collects contour labels and tunes the contour thresholds once 30 labels exist.
- `bench_quality.py`: automatic result vs the operator's corrections: speaker count, word-level speaker accuracy with best mapping, time error (DER-like), name accuracy from voice profiles, missed and extra turn boundaries, word edits, contour agreement with a confusion matrix, stage timings. `--sweep` re-diarizes with other thresholds against the same truth. Results are appended to `calibration/bench.md`.
- `get_models.py`: downloads the two diarization models (45 MB) into `models/diar`.
- Measured on an 18-minute four-person meeting: text (medium) 634 s, roles 146 s (RTF 0.13), intonation 6 s; cross-speaker cosine ≤ 0.51, same speaker across cuts 0.88 to 0.96; fixed `--clusters 4` gave 82% word agreement against the automatic merge pipeline's result.
