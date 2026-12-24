# sayso-ui: подключение

Окно sayso – pywebview и WebView2, обычные HTML, CSS и JS без сборки. Библиотека одна – Motion (`ui/motion.js`), интернета может не быть.

## Что переносится

1. `assets/sayso-ui.css`, `assets/sayso-ui.js` и `assets/fonts/` кладутся в `ui/`.
2. Нужные иконки из `assets/icons/` собираются в один набор `<symbol id="i-имя">` внутри страницы, как делает `scripts/build_library.py`. Вывод: `saysoUI.icon("mic")` вставляет иконку целиком; через `<use>` она не будет двигаться.
3. `body` получает класс `s-app`.
4. `ui/glass.js` рисует небо, преломление краёв и волны; без него стекло – просто размытие.
5. Лицензии Manrope, Lucide, Motion и coss ui идут вместе с программой.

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

Стекло: `data-solid` на `<html>` – панели непрозрачные (настройка «Стекло»). На прозрачность в Windows не смотреть.

Шрифт: Manrope по умолчанию, Segoe UI – `document.documentElement.dataset.font = "segoe"`. После смены переставить метки вкладок: `saysoUI.place()`.

Списки, подсказки и сообщения `saysoUI` сам поднимает поверх открытого `<dialog>`.

Правила скорости, проверены на 120 Гц и Intel Iris Xe (24.12.2026: распознавание медленнее не больше чем на 4 %, кадры 8,3 мс):

- Неподвижная панель показывает готовую картинку размытого неба, `backdrop-filter` остаётся только у плашек, под которыми что-то ездит.
- Небо – canvas 480×300 на тему; вторая тема готовится в паузе.
- Волна и лента – готовая картинка, заново рисуется только кусочек у бегунка. Рисунок волны записи условный: он зависит от записи, но не от звука.
- Под открытым окном и под файлами над списком волна не рисуется. Вечных CSS-анимаций нет.
- Скрытый экран: `visibility:hidden; content-visibility:hidden`. Реплики – пачками по 10; `<span>` на каждое слово – только у звучащей.
- Строки списка живут между обновлениями: обновлять по ключу записи.
