<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/banner-ru-light.png">
    <img src="docs/media/banner-ru-dark.png" alt="Soyka: расшифровка с ролями на вашем компьютере" width="100%">
  </picture>
</p>

<p align="center">Превращает записи встреч, созвонов, лекций и интервью в текст, разделённый по говорящим. Работает на вашем компьютере: без облака, регистрации и подписки.</p>

<p align="center">
  <a href="https://github.com/hjka1/soyka/releases/latest"><b>Скачать для Windows</b></a> |
  <a href="#установка">Установка</a> |
  <a href="#модели">Модели</a> |
  <a href="#конфиденциальность">Конфиденциальность</a> |
  <a href="README.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/hjka1/soyka/releases/latest"><img alt="версия" src="https://img.shields.io/github/v/release/hjka1/soyka?style=flat-square&label=версия&color=5cc8ff"></a>
  <a href="https://github.com/hjka1/soyka/actions/workflows/rust.yml"><img alt="тесты" src="https://img.shields.io/github/actions/workflow/status/hjka1/soyka/rust.yml?branch=main&style=flat-square&label=тесты"></a>
  <img alt="Windows 10, 11" src="https://img.shields.io/badge/Windows-10%20%7C%2011-121a33?style=flat-square">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-2fbf9a?style=flat-square"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/window-review-ru-light.webp">
    <img src="docs/media/window-review-ru-dark.webp" alt="Расшифровка в Soyka: участники, их реплики, плеер" width="100%">
  </picture>
</p>

## Что умеет

- **Текст по говорящим.** Перетащите аудио или видео – получится расшифровка с именами говорящих и субтитры. Число участников определяется само, его можно и задать.
- **Правки.** Текст правится как обычный документ. Участников можно переименовать, реплики – передать другому, запись – слушать с любой реплики.
- **Узнаёт голоса.** Один раз назовите участника, и в следующих записях он будет подписан по голосу.
- **Диктофон.** Пишет микрофон и звук компьютера (созвон, видео) в один файл. Текст может появляться прямо во время разговора.
- **Копирование для чата.** Копирует расшифровку, одну или вместе с промптом, который можно изменить, – чтобы вставить в Claude, ChatGPT или другой чат.
- **Русский и английский язык программы**, светлая и тёмная темы.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/media/window-queue-ru-light.webp">
    <img src="docs/media/window-queue-ru-dark.webp" alt="Очередь записей" width="100%">
  </picture>
</p>

## Установка

1. Скачайте `Soyka_…_x64-setup.exe` со страницы [последней версии](https://github.com/hjka1/soyka/releases/latest).
2. Запустите. Windows может показать окно «Система Windows защитила ваш компьютер»: файл [пока не подписан](#подпись-установщика). Нажмите **Подробнее**, затем **Выполнить в любом случае**. Права администратора не нужны.
3. Откройте Soyka, добавьте запись и нажмите **Скачать и начать**. Модель распознавания скачивается один раз, дальше программа работает без интернета.

Нужны 64-разрядная Windows 10 или 11 и 1–2 ГБ на диске для программы и одной модели. Проверено на Windows 11. Удалить программу можно в параметрах Windows, раздел «Приложения». Записи и расшифровки останутся на своих местах, а настройки, голоса и модели – в `%LOCALAPPDATA%\soyka-rust`; если они больше не нужны, удалите эту папку.

## Модели

| Модель | Языки | Размер | Примечание |
|---|---|---|---|
| GigaAM v4 | русский и английский | 256 МБ | русская речь; самая быстрая |
| GigaAM Multilingual-v2 | 21 язык, среди них русский, английский, казахский, немецкий, французский, испанский | 828 МБ | другие языки, быстрее Whisper |
| Whisper small, medium, large-v3-turbo, large-v3 | около ста | 265–1082 МБ | английская и смешанная речь, названия на латинице |

Распознавание идёт на процессоре или на видеокарте с поддержкой Vulkan: Intel, AMD или NVIDIA. Пока проверено на видеокарте Intel; напишите, как работает на AMD и NVIDIA.

### Скорость и точность

Время расшифровки 30-минутной записи и доля верно распознанных слов. Замеры ещё идут, таблица заполняется.

| Модель | Core i5-13500H | Core i5-13450HX | Ryzen 7 7800X3D | Iris Xe | RTX 5050 | RTX 4070 |
|---|---|---|---|---|---|---|
| GigaAM v4 |  |  |  |  |  |  |
| GigaAM Multilingual-v2 |  |  |  |  |  |  |
| Whisper small |  |  |  |  |  |  |
| Whisper medium |  |  |  |  |  |  |
| Whisper large-v3-turbo |  |  |  |  |  |  |
| Whisper large-v3 |  |  |  |  |  |  |

## Где лежат файлы

У каждой записи своя папка, а в ней – по папке на модель:

```
Документы\Записи Soyka\Встреча\
  Встреча.m4a
  gigaam-v4-rnnt-cpp\
    Встреча – спикеры.txt     текст по говорящим
    Встреча – текст.txt       текст с метками времени
    Встреча – субтитры.srt    субтитры
```

Файл, добавленный из другого места, копируется в папку рядом с ним, оригинал не меняется.

## Конфиденциальность

Записи, расшифровки и голоса остаются на вашем компьютере. Программа никуда не передаёт информацию, если об этом не попросил тот, кто ею пользуется или устанавливает её. Исключение одно – проверка обновлений, её можно выключить.

Интернет нужен для скачивания того, что вы выбрали: модели берутся с Hugging Face и GitHub. Установщик скачает Microsoft WebView2, если его нет в Windows. Сбора статистики нет.

При запуске программа читает на GitHub файл с номером последней версии. О вас и ваших записях она при этом ничего не передаёт; GitHub, как при любом скачивании, видит IP-адрес. Новая версия скачивается и ставится только по вашей кнопке. Выключить проверку: Настройки → О программе.

По сохранённым голосам можно узнать человека, поэтому обращайтесь с ними и с расшифровками как с персональными данными. Записывайте и расшифровывайте людей, только когда имеете на это право, и говорите им об этом. Подробнее – [SECURITY.md](SECURITY.md) (на английском).

## Подпись установщика

Установщик собирает [GitHub Actions](.github/workflows/release.yml) из исходного кода этого репозитория. Бесплатную подпись предоставляет [SignPath.io](https://about.signpath.io), сертификат – [SignPath Foundation](https://signpath.org): заявка подана, а уже выпущенные установщики не подписаны.

- Вносит изменения, проверяет их и одобряет выпуск версий: [hjka1](https://github.com/hjka1)
- Политика конфиденциальности – [выше](#конфиденциальность)

## Сборка из исходного кода

Программа написана на Rust, окно – HTML в Tauri. Как собрать – [rust/README.md](rust/README.md). Чем помочь – [CONTRIBUTING.md](CONTRIBUTING.md), что изменилось – [CHANGELOG.md](CHANGELOG.md) (оба на английском).

## Лицензии

Soyka – под [лицензией MIT](LICENSE), выросла из проекта [voice-roles](https://github.com/criocore/voice-roles). Модели и библиотеки принадлежат авторам: GigaAM (MIT, Сбер), Whisper (MIT, OpenAI), Silero VAD (MIT), pyannote segmentation 3.0 (MIT), TitaNet-small (CC-BY-4.0, NVIDIA NeMo), transcribe.cpp и ggml (MIT), sherpa-onnx (Apache-2.0). FFmpeg (LGPL-3.0) ставится рядом с программой отдельными файлами. Полные тексты – в файле `LICENSES.txt` в папке программы.

<p align="center">Сделано с Claude Code | <a href="README.md">English version</a></p>
