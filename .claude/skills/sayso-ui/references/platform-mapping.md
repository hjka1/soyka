# sayso-ui: подключение

Окно sayso – pywebview и WebView2, обычные HTML, CSS и JS без сборки. Библиотек нет, интернета может не быть.

## Что переносится

1. `assets/sayso-ui.css`, `assets/sayso-ui.js` и `assets/fonts/` кладутся в `ui/`.
2. Нужные иконки из `assets/icons/` собираются в один набор `<symbol id="i-имя">` внутри страницы, как делает `scripts/build_library.py`. Вывод: `saysoUI.icon("mic")` вставляет иконку целиком; через `<use>` она не будет двигаться.
3. `body` получает класс `s-app`.
4. Лицензии Inter, Lucide и coss ui идут вместе с программой.

## Тема

`data-theme="light"` или `"dark"` стоит на `<html>`. Выбор в настройках: «как в Windows», «светлая», «тёмная».

```js
const win = matchMedia("(prefers-color-scheme: dark)");
function applyTheme(choice) { // "auto" | "light" | "dark"
  document.documentElement.dataset.theme = choice === "auto" ? (win.matches ? "dark" : "light") : choice;
}
win.addEventListener("change", () => applyTheme(settings.theme));
```

Когда тему выбирает человек, звать `saysoUI.theme(() => applyTheme(choice), event)`: новая тема откроется кругом от нажатия. При запуске и смене темы самой Windows – просто `applyTheme`.

Тему ставить до первого показа окна, иначе оно мигнёт белым. Фон самого окна pywebview (`background_color`) должен совпадать с `--background`.

## Требования к WebView2

`linear()`, `@starting-style`, `overlay` и `transition-behavior: allow-discrete` есть с версии 117. Волна смены темы (`startViewTransition`) – с версии 111. На старой версии элементы появятся без анимации.

## Движение и нагрузка

Настройка «Меньше движения»: `saysoUI.less(true)`, вернуть – `saysoUI.less(false)`. Действует так же, как выключенные эффекты Windows; если они выключены в самой Windows, включить движение отсюда нельзя.

Шрифт: Inter по умолчанию, Segoe UI – `document.documentElement.dataset.font = "segoe"`. После смены переставить метки вкладок: `saysoUI.place()`.

Списки, подсказки и сообщения `saysoUI` сам поднимает поверх открытого `<dialog>`.

Распознавание занимает процессор, поэтому бесконечные анимации допустимы только у работающей записи и у кнопки записи, и только через `transform` и `opacity`. При переносе сравнить скорость распознавания с открытым окном и без блика.

Список очереди сейчас перерисовывается целиком. Для `leave`, `back` и `flip` строки должны сохраняться между обновлениями: обновлять их по ключу записи.
