"use strict";
// Обновление программы: Настройки → «О программе» и кнопка над «Настройками», когда вышла новая версия. Что происходит,
// знает программа (rust/src/update.rs): она присылает состояние целиком, страница его показывает.
let up = {kind: "", version: "", next: "", mb: 0, pct: 0, error: "", auto: true, installed: true};
const UP_ACT = {   // состояние -> кнопки в настройках
  "": () => `<button class="s-btn sm" data-up="check">${T`Проверить`}</button>`,
  checking: () => `<button class="s-btn sm" disabled>${T`Проверить`}</button>`,
  fresh: () => UP_ACT[""](),
  found: () => `<button class="s-btn ghost sm" data-up="news">${T`Что нового`}</button><button class="s-btn primary sm" data-up="get">${T`Обновить`}</button>`,
  loading: () => `<button class="s-btn sm" data-up="cancel">${T`Отмена`}</button>`,
  ready: () => `<button class="s-btn ghost sm" data-up="news">${T`Что нового`}</button><button class="s-btn primary sm" data-up="install">${T`Установить`}</button>`,
};
const UP_SIDE = {found: () => ["download", T`Обновить до ${up.next}`], loading: () => ["download", T("Скачивается обновление")], ready: () => ["rotate-ccw", T`Установить ${up.next}`]};
function updateSay() {
  const pct = up.pct + (LANG === "en" ? "%" : " %");
  return !up.installed ? T("Программа запущена без установки") : up.error ? tr(up.error) : up.kind === "checking" ? T("Проверяются обновления…") : up.kind === "fresh" ? T("Установлена последняя версия")
    : up.kind === "found" ? T`Доступна версия ${up.next}, ${up.mb} МБ` : up.kind === "loading" ? T`Скачивается версия ${up.next}: ${pct}`
    : up.kind === "ready" ? T`Версия ${up.next} скачана. Для установки программа перезапустится` : "";
}
let upShown = null;   // какие кнопки стоят: меняются только вместе с состоянием, чтобы не терять фокус
function drawUpdate() {
  $("upName").textContent = `Soyka ${up.version}`;
  $("upSay").textContent = updateSay(); $("upSay").classList.toggle("warn", !!up.error);
  $("upAuto").checked = up.auto; $("upAuto").closest("li").hidden = !up.installed;
  $("upBar").hidden = up.kind !== "loading"; $("upBar").firstElementChild.style.transform = `scaleX(${up.pct / 100})`;
  const key = up.installed && `${up.kind}|${up.next}`;
  if (key === upShown) return;
  upShown = key;
  const act = $("upAct"), held = act.contains(document.activeElement), side = UP_SIDE[up.kind], e = $("up"), was = !e.hidden && e.firstChild;
  act.innerHTML = up.installed ? UP_ACT[up.kind]() : `<button class="s-btn sm" data-up="news">${T`Скачать установщик`}</button>`;
  if (held) { const b = act.querySelector("button:last-child"); b.disabled ? navs.find(n => n.dataset.go === "about").focus() : b.focus(); }
  if (side) { const [icon, text] = side(); e.innerHTML = `<button class="s-btn" data-up="show">${I(icon)}<span>${esc(text)}</span></button>`; }
  if (!!side !== !!was) fold(e, !!side);
}
let upTold = 0;   // сколько раз программа прислала состояние сама
function updateEvent(s) { upTold++; up = s; drawUpdate(); }
async function loadUpdate() {
  const told = upTold, s = await api.updates();
  if (told === upTold) updateEvent(s);   // иначе ответ уже старый: пока он шёл, пришло новое состояние
  if (up.updated) soykaUI.toast(T`Программа обновлена до версии ${up.version}`);
}
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-up]");
  if (!b || !api) return;
  switch (b.dataset.up) {
    case "show": part = "about"; setOpener.click(); break;
    case "check": api.update_check(); break;
    case "get": api.update_get(); break;
    case "cancel": api.update_cancel(); break;
    case "news": toast(await api.update_news(), true); break;
    case "install": toast(await api.update_install(), true); break;   // получилось – окно закрывается
  }
});
$("upAuto").onchange = async e => {
  try { await api.update_auto(e.target.checked); }
  catch (x) { e.target.checked = up.auto; toast(String(x.message || x), true); }
};
