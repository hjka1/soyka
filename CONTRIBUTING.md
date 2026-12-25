# Contributing

Thanks for looking. The most useful contributions right now are reports: Soyka was built and checked on a few computers and a handful of Russian recordings.

## Reports that help

- **Graphics cards.** Does recognition work on your AMD or NVIDIA card, and how long does a recording take on it and on the processor? The card, the driver version and the model are enough.
- **Languages.** How well does it do with languages other than Russian, and with which model?
- **Voices.** Did it recognise the same people on another day or with another microphone?
- **Errors.** What you did, what happened, the version of Soyka, and the lines from the log (Settings → Folders). The log contains names of recordings and people, so read it through first.

Never attach recordings or transcripts of other people.

## The program

It lives in `rust/`, its window in `ui/`. How to build and test it is in [rust/README.md](rust/README.md) (in Russian).

```
cd rust
cargo test --profile quick --lib
cd ..
python -m pytest tests    # the window's page: translations, icons, the text editor
```

- It works without the internet once a model is downloaded: no cloud calls, no telemetry.
- Behaviour goes with a test. The tests need no models, recordings or network.
- The window's phrases are written in Russian and used as keys; every new phrase needs an English translation in `ui/en.js`.
- A new library or model needs its licence in `rust/licenses.py`: the installer does not build without it.
- Comments and commit messages are in Russian, this document and the changelog in English.

## Pull requests

One topic per pull request. Say what you ran live (OS, CPU, recording) and what you did not. Code is under MIT; by contributing you agree to those terms and to the [code of conduct](CODE_OF_CONDUCT.md).
