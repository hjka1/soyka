# sayso на Rust

Перенос программы с Python: запись → текст (GigaAM v4 через transcribe.cpp, Whisper – своим движком) → спикеры → те же файлы, что пишет Python,
очередь, правки, модели, плеер, диктофон с текстом на ходу. Пока это проба, в sayso для пользователей не входит.

## Собрать

Нужны Visual Studio Build Tools 2022 (C++) и Rust (`x86_64-pc-windows-msvc`), в `PATH` – ffmpeg.

```powershell
venv\Scripts\python rust\prebuilt.py    # один раз: transcribe.cpp из пакета Python, ggml для Whisper (21 МБ с GitHub)
cd rust
whisper\build.bat                        # один раз и после правок в whisper\: sayso_whisper.dll рядом с программой
$env:TRANSCRIBE_DIR = "C:\Agents\sayso\rust\target\transcribe"
cargo test --release
cargo build --release
# пауза, «Стоп», продолжение на настоящей записи (2 минуты):
$env:SAYSO_TEST_RECORDING = "<запись>"; cargo test --release --test stop -- --ignored --nocapture
# то же с Whisper: $env:SAYSO_TEST_MODEL = "whisper-medium"; $env:SAYSO_TEST_DEVICE = "vulkan"
```

Первая сборка качает sherpa-onnx (120 МБ, статическая библиотека) с GitHub.

## Запустить

```powershell
$env:SAYSO_HOME = "<папка данных>"   # не задана – %LOCALAPPDATA%\sayso-rust; данные нынешней sayso не трогает
rust\target\release\sayso-probe.exe <запись> [--model whisper-medium] [--lang ru] --speakers [--clusters N] [--device cpu|vulkan] [--force]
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

## Whisper

Движок – порт whisper.cpp на Rust из проекта [vibe](https://github.com/thewh1teagle/vibe) (MIT, коммит 0a957b0), лежит
в `whisper/engine`, лицензия рядом. Внутри ggml 0.22 с Vulkan: любая видеокарта, Vulkan SDK не нужен. Собирается отдельной
`sayso_whisper.dll` (58 МБ): её ggml требует динамической среды C++, а sherpa-onnx в программе – статической.

Что изменено в движке (`engine/src/full.rs`):

- Перебор вариантов. В vibe и whisper.cpp пять вариантов на каждом шаге берутся случайно, и пропадают целые фразы;
  теперь это пять самых вероятных (`beam_search`).
- Хвост куска. Если модель закончила фразу раньше, чем кончился звук, остаток дослушивается (`finish_tail`).
- Время слов во втором и следующих окнах куска считается от начала окна; у языков без пробелов слово – каждый знак.

Whisper medium, 7 минут, эталон 902 слова (23.12.2026, i5-13500H, Iris Xe):

| Движок | Ошибок в словах | Пропало слов | Текст, с |
|---|---|---|---|
| faster-whisper (sayso на Python), процессор, два прогона | 7,8 и 11,6 % | 23 и 37 | 196 |
| vibe как есть, видеокарта | 17,3 % | 75 | 152 |
| с изменениями в этой программе, видеокарта | 13,1 % | 50 | 120 |
| то же, процессор | 14,4 % | 46 | 228 |

Эталон сделан правкой текста faster-whisper, это даёт ему фору. Время слов движок прикидывает: расхождение с GigaAM
обычно 0,27 с (у faster-whisper – 0,08), на ролях не сказалось.

Модели – `models/whisper-cpp/`: small, medium и large-v3-turbo в 8 битах, large-v3 в 5. Метка результатов та же, что у
Python (`whisper-medium`): расшифровки и место остановки общие.

## Windows притормаживает фоновые программы

Когда окно не на переднем плане, Windows придерживает его потоки, и onnxruntime считает вдвое дольше: разметка
голосов 62 с вместо 29. Лечится вызовом `cpu::full_speed()` в потоке, который считает; он нужен в каждом новом таком потоке. У Whisper считают потоки OpenMP,
до них не дотянуться: на время каждого куска притормаживание снимается со всей программы (`cpu::FullSpeed`). Там же
снимается закрепление за быстрыми ядрами: на всех ядрах Whisper быстрее на 15 %.

## Текст на ходу

На одном звуке с Python совпали границы всех фраз (комната – 49, созвон с эхом – 85), участники и их голоса. Слова
отличаются в 5–8 фразах: модель меняет слово от округления в седьмом знаке, у самого Python так же.

## Чего нет

Остальные модели Python (GigaAM на onnxruntime, OpenVINO, CUDA), перевод старой папки данных, установщик.
