# sayso на Rust

Перенос программы с Python: запись → текст (GigaAM v4 через transcribe.cpp) → спикеры → те же файлы, что пишет Python,
очередь, правки, модели, плеер, диктофон с текстом на ходу. Пока это проба, в sayso для пользователей не входит.

## Собрать

Нужны Visual Studio Build Tools 2022 (C++) и Rust (`x86_64-pc-windows-msvc`), в `PATH` – ffmpeg.

```powershell
venv\Scripts\python rust\prebuilt.py rust\target\transcribe   # один раз: dll transcribe.cpp из пакета Python
cd rust
$env:TRANSCRIBE_DIR = "C:\Agents\sayso\rust\target\transcribe"
cargo test --release
cargo build --release
# пауза, «Стоп», продолжение на настоящей записи (2 минуты):
$env:SAYSO_TEST_RECORDING = "<запись>"; cargo test --release --test stop -- --ignored --nocapture
```

Первая сборка качает sherpa-onnx (120 МБ, статическая библиотека) с GitHub.

## Запустить

```powershell
$env:SAYSO_HOME = "<папка данных>"   # не задана – %LOCALAPPDATA%\sayso-rust; данные нынешней sayso не трогает
rust\target\release\sayso-probe.exe <запись> --speakers [--clusters N] [--device cpu|vulkan] [--force]
```

Папка моделей берётся из `settings.json` в папке данных (`"models_dir"`), как у Python.

Окно – та же страница `ui/`, что у Python, без изменений; мост к ней – `src/api.rs`, само окно (Tauri 2) – `window/`:

```powershell
cargo run --profile quick -p sayso-window      # для разработки
cargo build --release -p sayso-window          # target\release\sayso.exe, 10 минут
.\sayso.bat                                    # открыть собранное с моделями из этой папки проекта
```

## Сверка с Python (22.12.2026, i5-13500H, Iris Xe)

Файлы «– текст.txt», «– субтитры.srt», «– спикеры.txt» совпали побайтно, в `.auto.json` – все слова, время и говорящие:

| Запись | Устройство | Участников задано | Слов |
|---|---|---|---|
| 7 минут | процессор | 3 | 902 |
| 7 минут | видеокарта | 3 | 901 |
| 7 минут | процессор | нет, определяет сама | 902 |
| 10 минут | видеокарта | 3 | 1188 |

7 минут за 52 с на процессоре и 46 с на видеокарте (у Python 60 и 53). Программа с библиотеками – 73 МБ без моделей
и ffmpeg, запуск – 0,03 с (у Python 0,85).

## Windows притормаживает фоновые программы

Когда окно не на переднем плане, Windows придерживает его потоки, и onnxruntime считает вдвое дольше: разметка
голосов 62 с вместо 29. Лечится вызовом `cpu::full_speed()` в потоке, который считает; он нужен в каждом новом таком потоке.

## Текст на ходу

На одном звуке с Python совпали границы всех фраз (комната – 49, созвон с эхом – 85), участники и их голоса. Слова
отличаются в 5–8 фразах: модель меняет слово от округления в седьмом знаке, у самого Python так же.

## Чего нет

Whisper и остальные модели Python (GigaAM на onnxruntime, OpenVINO, CUDA), перевод старой папки данных, установщик.
