"use strict";
// Каркас окна: события из программы, вкладки, вопросы и сообщения, диктофон и вкладки правок.
// Экран «Записи» – queue.js, боковая колонка – side.js, плеер – player.js, редактор правок – review.js.
const $ = id => document.getElementById(id);
const LANG_NAMES = {auto: T("Определится сам"), ru: T("Русский"), en: T("Английский"), uk: T("Украинский"), be: T("Белорусский"),
  kk: T("Казахский"), ky: T("Киргизский"), uz: T("Узбекский"), tg: T("Таджикский"), tk: T("Туркменский"), az: T("Азербайджанский"),
  hy: T("Армянский"), ka: T("Грузинский"), tt: T("Татарский"), ba: T("Башкирский"), de: T("Немецкий"), fr: T("Французский"),
  es: T("Испанский"), it: T("Итальянский"), pt: T("Португальский"), nl: T("Нидерландский"), pl: T("Польский"), ro: T("Румынский"),
  cs: T("Чешский"), tr: T("Турецкий"), he: T("Иврит"), ar: T("Арабский"), zh: T("Китайский"), ja: T("Японский"), ko: T("Корейский")};

let api = null, info = null, snap = null, voices = [], modelRows = [];
let live = {};             // id -> {stages, index, frac, what, top}: прогресс записи в работе; top – доля, ниже которой она не опускается
let statusText = "";       // последнее сообщение программы: скачивание, загрузка модели
let fatalOff = () => {};   // убрать сообщение, почему очередь не пошла
let shownSettingsError = "";

for (const k in soykaUI.words) soykaUI.words[k] = T(soykaUI.words[k]);
const I = soykaUI.icon;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const hms = s => { s = Math.max(0, Math.round(s || 0)); return [s / 3600 | 0, (s % 3600) / 60 | 0, s % 60].map(v => String(v).padStart(2, "0")).join(":"); };
const ms = s => { s = Math.max(0, Math.round(s || 0)); return s >= 3600 ? hms(s) : `${s / 60 | 0}:${String(s % 60).padStart(2, "0")}`; };
function plural(n, a, b, c) { if (LANG === "en") return n === 1 ? a : c; n = Math.abs(n) % 100; if (n > 10 && n < 20) return c; n %= 10; return n === 1 ? a : n >= 2 && n <= 4 ? b : c; }
const toast = (msg, error = false) => { if (msg) soykaUI.toast(tr(msg), {error}); };   // и по-русски от программы
const ask = (title, yes, text = "", danger = true) => soykaUI.ask(tr(title), text, yes, {danger});   // -> Promise: согласились ли
function ask3(title, text, mid, yes) {   // -> Promise: "" (отмена), "mid" или "yes"
  return new Promise(resolve => {
    const d = document.createElement("dialog");
    d.className = "s-dialog s-app";
    d.innerHTML = `<h2>${esc(title)}</h2>${text ? `<p>${esc(text)}</p>` : ""}<footer class="three"><button class="s-btn" autofocus value="">${T`Отмена`}</button><button class="s-btn" value="mid">${esc(mid)}</button><button class="s-btn primary" value="yes">${esc(yes)}</button></footer>`;
    document.body.append(d);
    d.onclick = e => { const b = e.target.closest("button"); if (b) d.close(b.value); else if (e.target === d) d.close(""); };
    d.onclose = () => { resolve(d.returnValue); setTimeout(() => d.remove(), 220); };
    d.showModal();
  });
}
// под открытым окном клавиши остального окна (Ctrl+S, Ctrl+F, пробел) не действуют
document.body.addEventListener("keydown", e => { if (e.target.closest("dialog[open]")) e.stopPropagation(); });
const split = n => { const i = n.lastIndexOf("."); return i > 0 ? [n.slice(0, i), n.slice(i)] : [n, ""]; };

// ---------------------------------------------------------------- события из программы
window.soyka = {
  event(e) {
    const id = e.id;
    switch (e.type) {
      case "start": { if (ended === id) ended = ""; const it = snap && itemOf(id); live[id] = {stages: [], index: 0, frac: 0, what: "", top: it && it.state === "paused" && it.total ? it.pos / it.total : 0}; refresh(); break; }
      case "stages": if (live[id]) live[id].stages = e.stages; renderRunning(); break;
      case "stage": if (live[id]) Object.assign(live[id], {index: e.index, frac: 0, what: ""}); renderRunning(); break;
      case "progress": if (live[id]) Object.assign(live[id], {frac: e.frac, what: e.what}); renderRunning(); break;
      case "wave": { const it = snap && itemOf(id); if (it) { it.wave = e.wave; drawBig(); } break; }   // звук прочитан: волна поднимается
      case "status": setStatus(e.text); break;
      case "loading": fatalOff(); setStatus(T("Модель загружается в память…")); refresh(); break;
      case "loaded": setStatus(""); break;
      case "done":   // распознавание могло пополнить голоса; минуты – до списка, чтобы счётчик не сходил назад
        Promise.all([loadTotals(id), loadPeople()]).then(() => { delete live[id]; return refresh(); }).then(() => cheer(id)); break;
      case "skipped": delete live[id]; refresh(); break;
      case "stopped": delete live[id]; refresh(); break;
      case "error": delete live[id]; if (tabNow !== "t-queue") toast(T("Ошибка: ") + tr(e.text)); refresh(); break;
      case "fatal": setStatus(""); fatalOff(); fatalOff = soykaUI.toast(tr(e.text), {error: true}); refresh(); break;
      case "rename_error": toast(e.text); refresh(); break;
      case "queue": clearTimeout(waitAdd); toast(e.message); refresh(); break;
      case "download": dlSeq++; setDownloads({jobs: e.jobs, pct: e.pct, auto: e.auto}); break;
      case "people": loadPeople(); break;
      case "devices": api.info().then(i => { info = i; drawDefault(); if (snap) drawOptions(); }); break;
      case "models": got = e.key; setStatus(""); toast(e.text, true); loadModels().then(refresh); break;
      case "applied": recFinal = ""; refresh(); break;   // правки применены: готовый текст – заново
      case "live": liveEvent(e); break;
      case "review": reviewEvent(e); break;
      case "live_loaded": if (/^Загрузка модели/.test(statusText) && !(snap && snap.busy)) setStatus(""); break;
      case "update": updateEvent(e); break;
      case "leave": leaving(); break;
      case "paused": case "resumed": case "renamed": case "idle": refresh(); break;
    }
  },
};

window.addEventListener("pywebviewready", async () => {
  api = window.pywebview.api;
  api.review_close();   // окно перезагрузилось: вкладки правок нет
  await Promise.all([loadModels(), loadPeople(), loadSettings(true), loadTotals()]);   // до списка записей: в нём названия моделей, цвета людей и минуты
  await refresh();
  loadRec(); comeBack(); loadUpdate();
  const me = await api.me();
  if (!me.asked) askMe(true);   // первый запуск: «Как вас зовут?»
  info = await api.info();   // проверка видеокарт – несколько секунд
  drawMore(); drawDefault(); drawOptions();
});

let askSeq = 0, gotSeq = 0, dlSeq = 0;   // ответы приходят не по порядку: более старый новый не затирает
async function refresh() {
  if (!api) return;
  const my = ++askSeq, dls = dlSeq, s = await api.snapshot();
  if (my < gotSeq) return;
  gotSeq = my; snap = s;
  if (dls === dlSeq) setDownloads(s.downloads);
  const seen = drawQueue();
  drawFoot(); drawOptions(); syncPlayer(); renderRecJob();
  drawMore();
  if (s.settings_error && s.settings_error !== shownSettingsError) toast(shownSettingsError = s.settings_error, true);
  await seen;   // большая карточка могла перелетать: дальше – когда новая уже на экране
}
function setStatus(text) { statusText = text; if (snap) drawFootText(); }
async function loadPeople() { setPeople(await api.people()); }
function setPeople(list) { voices = list; renderVoices(); if (snap) drawQueue(); }   // у людей в записях – свои цвета

// ---------------------------------------------------------------- вкладки
let tabNow = "t-queue";
const PANES = ["t-queue", "t-rec", "t-review"], tabBtn = () => tabNow === "t-review" ? rv && rv.tab.firstChild : document.querySelector(`#tabs [data-tab="${tabNow}"]`);
function showTab(id) {
  const was = tabNow;
  tabNow = id; document.documentElement.dataset.screen = id;
  document.querySelectorAll(".side-in").forEach(s => { const on = s.dataset.for === id; if (on && s.hidden) soykaUI.move(s, {opacity: [0, 1]}, {duration: 200}); s.hidden = !on; });
  if (was === "t-review" && id !== "t-review") leaveReview();
  // плеер один: в правках – под расшифровкой, иначе – под очередью
  if (id === "t-review") $("rvPlayerSlot").append($("player")); else if ($("player").parentNode !== $("t-queue")) $("foot").before($("player"));
  drawLane();
  soykaUI.slide($("main"), PANES.indexOf(id));
  if (id === "t-rec" && api && !rec.recording) loadRec();   // микрофон могли подключить
  tight(); if (tabBtn()) soykaUI.choose(tabBtn());   // после экранов: ширина вкладок зависит от того, какая показана
  if (id === "t-queue") { bigNow === bigId() ? fitRows() : drawQueue(); drawBig(); if (over || !$("none").hidden) drawHush(0); }
  drawStrip();
}
document.querySelectorAll("#tabs [data-tab]").forEach(b => b.onclick = () => showTab(b.dataset.tab));
// правок открыто столько, что имена не читаются: остальные вкладки – значками
function tight() { const t = $("tabs"); t.classList.remove("tight"); t.classList.toggle("tight", [...t.querySelectorAll(".etab")].some(e => { const n = e.querySelector("[data-full]"); return e.offsetWidth < 120 && n.scrollWidth > n.clientWidth; })); }
const placeTabs = () => { tight(); soykaUI.place($("tabs"), true); };
addEventListener("resize", placeTabs); document.fonts.ready.then(placeTabs);
// ---------------------------------------------------------------- диктофон
// одна раскладка: кнопка, время и источники сверху, текст на ходу (или готовая расшифровка) – в рамке под ними
let rec = {recording: false, on: {mic: true, sys: true}, levels: {}, missing: {}, available: {}}, recTimer = null, recBusy = false;
let recJob = "";     // id сохранённой записи в очереди: когда распознается, её текст – в рамке
let recFinal = "";   // id записи, чей готовый текст показан вместо текста на ходу
let recSaved = false, recLast = 0;   // запись сохранили; сколько она длилась – время остаётся до следующей
async function showRecFinal(id) {   // распознана: в рамке – готовый текст с именами
  recFinal = id;
  const r = await api.result_lines(id);
  if (recJob !== id || !r.lines || !r.lines.length) return;
  const order = [], list = $("liveFinals");
  dropDrafts(); list.innerHTML = ""; liveHidden = false;
  for (const l of r.lines) {
    if (l.who && !order.includes(l.who)) order.push(l.who);
    const d = lineEl({start: l.start, who: l.who}, l.who ? order.indexOf(l.who) : null);
    d.lastChild.textContent = l.text; list.appendChild(d);
  }
  $("words").scrollTop = 0; renderLiveMode();
}
$("recSpeakers").checked = localStorage.getItem("soyka-rec-speakers") !== "0";
$("recSpeakers").onchange = () => { localStorage.setItem("soyka-rec-speakers", $("recSpeakers").checked ? "1" : "0"); drawNeeds(); };
function renderRecJob() {   // ход распознавания виден на экране «Записи»; здесь – только готовый текст
  const it = recJob && snap ? snap.items.find(x => x.id === recJob) : null;
  if (it && it.state === "done" && recFinal !== it.id) showRecFinal(it.id);
}
const hm = n => { n = Math.floor(n || 0); const h = n / 3600 | 0, m = (n / 60 | 0) % 60, s = String(n % 60).padStart(2, "0"); return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`; };   // 5:07, 1:05:07
function onAir(on) {   // идёт запись: точка и время на вкладке, если открыта другая
  const b = document.querySelector('#tabs [data-tab="t-rec"]');
  if (b.classList.contains("on-air") === on) return;
  b.classList.toggle("on-air", on); put("recT", on ? hm(0) : "");
  on ? b.setAttribute("aria-label", T("Диктофон, идёт запись")) : b.removeAttribute("aria-label");
  $("deck").classList.toggle("on", on); placeTabs();
}
const put = (id, text) => { const e = $(id), was = e.textContent.length; if (e.textContent !== text) e.textContent = text; return was !== text.length; };   // -> поменялась ли длина
const meter = peak => peak > 0 ? Math.max(0, Math.min(1, (20 * Math.log10(peak) + 60) / 60)) : 0;   // -60..0 дБ -> 0..1
// откуда пишется: на кнопке – устройство, с которого идёт запись, у него же галочка в списке. Пока не выбрали другое, это то,
// что стоит в Windows. Одно устройство – выбирать не из чего. Прежняя программа списка не даёт – остаётся название источника
const SRC = {mic: T("Микрофон"), sys: T("Звук компьютера")};
const devOf = s => rec.devices && rec.devices[s];
const usualOf = d => d.list.find(x => x.id === d.usual) || null;
function devNow(s) {   // с чего пишется; выбранное не подключено или не открылось – с того, что в Windows
  const d = devOf(s), c = d.chosen;
  return c && !(rec.recording && (rec.instead || {})[s]) && (d.list.find(x => x.id === c.id) || d.list.find(x => x.name === c.name)) || usualOf(d);
}
const isChosen = (d, x) => !!d.chosen && !!x && (x.id === d.chosen.id || x.name === d.chosen.name);
function devParts(name) {   // «Головной телефон (2- AirPods Pro)» -> тип и чьё устройство: так имена составляет Windows
  const m = /^(.+?) \((?:\d+- ?)?(.+)\)$/.exec(name);
  return m ? [m[1], m[2]] : [name, ""];
}
const goneText = name => T`«${name}» не подключено. Запись идёт с другого устройства`;
const midCut = (e, full) => { e.textContent = full; if (e.clientWidth && e.scrollWidth > e.clientWidth) e.textContent = cutText(full, e.clientWidth, getComputedStyle(e)).join(""); };
function renderDevs() {
  for (const b of document.querySelectorAll(".pick")) {
    const s = b.dataset.dev, d = devOf(s), now = d && devNow(s), lost = d && tr((rec.missing || {})[s] ? rec.missing[s] : rec.available[s] || "");
    const other = !!now && !!d.chosen && !isChosen(d, now), none = !!d && !now;
    const [name, whose] = now ? devParts(now.name) : [none ? s === "mic" ? T("Микрофон не найден") : T("Динамики не найдены") : SRC[s], ""];
    const key = () => name + whose + b.parentNode.clientWidth;
    if (b._name !== key()) { midCut(b.querySelector("span"), name); midCut(b.querySelector("small"), whose); b._name = key(); }
    b.disabled = !now || d.list.length < 2 && !other; b.classList.toggle("other", other); b.classList.toggle("absent", none && rec.on[s]);
    b.setAttribute("aria-label", SRC[s] + (now ? ": " + now.name : ""));
    tip(b.parentNode, !now ? lost : other ? goneText(d.chosen.name) : now.name);   // у самой кнопки, когда она не нажимается, подсказки не видно
  }
}
document.querySelectorAll(".pick").forEach(b => b.onclick = () => {
  const s = b.dataset.dev, d = devOf(s), now = devNow(s), c = d.chosen;
  const named = (x, i) => { const n = d.list.slice(0, i).filter(y => y.name === x.name).length; return x.name + (n ? ` (${n + 1})` : ""); };   // два одинаковых монитора
  const opts = d.list.map((x, i) => ({dev: x, text: named(x, i)}));
  const value = opts.find(o => o.dev === now).text;
  if (c && !d.list.some(x => isChosen(d, x))) opts.push({text: c.name, note: T("не подключено")});
  soykaUI.pop(b, opts, {role: "listbox", value, pick: async (t, o) => {
    if (!o.dev || o.dev === now && (!c || isChosen(d, now))) return;
    const r = await api.rec_device(s, o.dev.id === d.usual ? "" : o.dev.id);   // то, что стоит в Windows, – значит и дальше за ней
    if (r.error) return toast(r.error, true);
    rec = r; renderRec(); renderDevs();
  }});
  const box = [...document.querySelectorAll(".s-pop:not(.out)")].at(-1);
  if (!box || b.getAttribute("aria-expanded") !== "true") return;
  const head = document.createElement("div"), line = document.createElement("div"), at = document.activeElement;
  head.className = "dev-head"; head.textContent = s === "mic" ? T("Микрофоны") : T("Динамики и наушники"); line.className = "s-sep"; box.prepend(head, line);
  at.blur(); at.focus({preventScroll: true});   // подсветка строки – на новое место
  box.querySelectorAll(".s-opt").forEach((e, i) => { midCut(e.firstElementChild, opts[i].text); if (e.firstElementChild.textContent !== opts[i].text) e.dataset.tip = opts[i].text; e.toggleAttribute("data-gone", !opts[i].dev); });
});
const joins = {};   // {источник: сколько раз пробовали вернуть его в запись}
async function lookDevs() {   // подключили или отключили, пока смотрят на диктофон; в записи без одного источника – на любом экране
  const lost = rec.recording ? Object.keys(rec.missing || {}) : [];
  if (!api || !rec.devices || recBusy || !(tabNow === "t-rec" && !document.hidden || lost.length) || document.querySelector('.pick[aria-expanded="true"]')) return;
  const my = rec, i = await api.rec_info(), sig = x => JSON.stringify([x.devices, x.available]);
  if (rec.recording !== my.recording || rec.devices !== my.devices ) return;   // пока шёл ответ, выбрали другое
  if (sig(i) !== sig(rec)) { rec.devices = i.devices; rec.available = i.available; renderRec(); renderDevs(); }
  // не вышло сразу – потом раз в полминуты: устройство могла занять другая программа
  for (const s of lost) if (!i.devices[s].list.length) joins[s] = 0; else if ((joins[s] = (joins[s] || 0) + 1) < 4 || joins[s] % 12 === 0) { const r = await api.rec_join(s); if (rec.recording && r.recording) { rec = r; renderRec(); renderDevs(); } }
}
setInterval(lookDevs, 2500);
new ResizeObserver(renderDevs).observe(document.querySelector(".srcs"));   // пока вкладка скрыта, ширины нет и имя не укоротить
const recCan = s => !rec.available[s] && !rec.missing[s];
const recNone = () => !["mic", "sys"].some(s => rec.on[s] && recCan(s));
function renderRec() {
  document.querySelectorAll(".src [data-src]").forEach(b => {
    const s = b.dataset.src, can = recCan(s), on = !!rec.on[s] && can;
    b.setAttribute("aria-pressed", String(on)); b.disabled = !can;
    b.dataset.tip = (on ? T("Выключить ") : T("Включить ")) + b.getAttribute("aria-label").toLowerCase();
    if (can) delete b.parentNode.dataset.tip; else b.parentNode.dataset.tip = tr(rec.available[s] || rec.missing[s]);   // недоступная кнопка мышь не ловит – причина у строки
    soykaUI.swap(b, b.dataset.icons.split("|")[on ? 0 : 1]);
    soykaUI.level($("m-" + s), rec.recording && on ? meter(rec.levels[s] || 0) : 0);
  });
  const none = recNone(), on = rec.recording, b = $("recBtn"), say = $("deckSay");
  put("clock", hm(on ? rec.sec : recLast));
  onAir(on); if (on && put("recT", hm(rec.sec)) && tabNow !== "t-rec") placeTabs();
  b.setAttribute("aria-pressed", String(on));
  b.setAttribute("aria-label", recBusy ? (on ? T("Сохраняется") : T("Запускается")) : on ? T("Остановить") : T("Запись"));
  const text = none ? (on ? T("Оба источника выключены") : T("Включите микрофон или звук компьютера"))
    : on ? T("Идёт запись") : recSaved ? T("Сохранено") : T("Готов к записи");
  b.setAttribute("aria-busy", String(recBusy));
  b.setAttribute("aria-disabled", String(none && !on));
  if (say.textContent !== text) say.textContent = text;
}
async function loadRec() {
  rec = await api.rec_info(); renderRec(); renderDevs();
  if (!rec.recording) loadPP();
  else { clearInterval(recTimer); recTimer = setInterval(pollRec, 100); }   // страница открылась заново посреди записи
  if (localStorage.getItem("soyka-live") === "1" && !rec.live) setLive(true, true);   // модель – заранее
  else { $("liveOn").checked = !!rec.live; renderLiveMode(); }
}
async function pollRec() {
  const {missing = {}, instead = {}, opens} = rec, my = rec;
  const now = await api.rec_state();
  if (rec !== my) return;   // пока шёл ответ, сменили устройство
  rec = {...now, available: rec.available, devices: rec.devices};
  for (const s in rec.missing) if (!missing[s]) toast(SRC[s] + T(" отключился: ") + tr(rec.missing[s]));
  renderRec(); if (Object.keys(rec.missing).join() !== Object.keys(missing).join()) renderDevs();
  if (rec.opens !== opens && rec.recording) { const i = await api.rec_info(); rec.devices = i.devices; rec.available = i.available; renderDevs(); }   // устройство отключили, запись идёт с другого
  for (const s in rec.instead) if (!instead[s]) toast(goneText(rec.instead[s]));
}
document.querySelectorAll(".src [data-src]").forEach(b => b.onclick = async () => {
  const {available, devices} = rec; rec = {...await api.rec_source(b.dataset.src, !rec.on[b.dataset.src]), available, devices}; renderRec();
  if (rec.recording && recNone()) toast(T("Оба источника выключены"));
});
$("recBtn").onclick = async () => {
  if (recBusy || (recNone() && !rec.recording)) return;   // с текстом на ходу запуск ждёт загрузки модели
  recBusy = true; renderRec();
  try {
    if (!rec.recording) {
      const r = await api.rec_start();
      if (r.error) return toast(r.error, true);
      rec = {...r, available: rec.available, devices: rec.devices};
      joins.mic = joins.sys = 0; recSaved = false; recLast = 0; recJob = ""; recFinal = ""; glass.rewind(); clearLive(); loadPP();
      if (r.live_error) liveOff(tr(r.live_error) + T(". Запись идёт без текста на ходу"));
      const lost = Object.values(rec.missing);
      if (lost.length) toast(T("Пишется без: ") + lost.map(tr).join("; "));
      for (const s in r.instead) toast(goneText(r.instead[s]));
      recTimer = setInterval(pollRec, 100);
    } else {
      clearInterval(recTimer); recTimer = null; recLast = rec.sec;
      const r = await api.rec_stop($("recSpeakers").checked);
      if (r.error) toast(r.error, true);
      else {
        dropDrafts(); recJob = r.id; recSaved = true;
        if (!r.id) toast(T`Сохранено в ${r.path}, но в очередь запись не встала`, true);   // файл не скопировался в свою папку
        else toast(r.message);
        refresh();
        loadPP();   // следующая запись – со своими участниками
      }
      await loadRec();
    }
  } catch (e) { toast(String(e.message || e), true); }
  finally { recBusy = false; renderRec(); }
};

// ---------------------------------------------------------------- текст на ходу
// закреплённые фразы – по времени в #liveFinals, черновики (серым, по одному на источник) – под ними.
// Черновик дописывается: новые слова проявляются, а закрепившись, он темнеет на месте
let liveBusy = false;
let liveHidden = false;   // «Текст на ходу» выключили сами: рамка без текста, пока не включат или не начнут новую запись
async function setLive(on, quiet = false) {
  liveBusy = true; $("liveOn").disabled = true;
  let r;
  try { r = await api.live_set(on); }
  catch (e) { r = {on: false, error: String(e.message || e)}; }
  finally { liveBusy = false; $("liveOn").disabled = false; }
  $("liveOn").checked = r.on;
  if (!on) liveHidden = true; else if (r.on) liveHidden = false;
  localStorage.setItem("soyka-live", r.on ? "1" : "0");
  liveNeed = r.need ? r.need.replace("row-", "") : "";   // модели нет: под переключателем – «Скачать»
  $("liveNote").textContent = tr(r.need ? r.error : quiet ? "" : r.error || ""); drawNeeds();
  if (!r.on && !r.need && quiet) localStorage.setItem("soyka-live", "0");
  renderLiveMode();
}
$("liveOn").onchange = () => setLive($("liveOn").checked);
function renderLiveMode() {   // в рамке одно из трёх: текст, «появится, когда заговорят» или «появится после записи»
  const text = !liveHidden && ($("liveFinals").children.length || $("liveDrafts").children.length);
  const s = text ? "text" : $("liveOn").checked ? "wait" : "off";
  document.querySelectorAll("#paper>*").forEach(x => x.classList.toggle("off", x.dataset.s !== s));
}
let voiceLabels = {};   // номер участника -> подпись (после переименования и объединения – новая)
const voiceOf = e => e.voice ?? (e.src === "mic" ? 0 : null);   // цвет: у участника свой, у сказанного в микрофон – пользователя
function setWho(d, who) {
  const w = d.children[1]; if (w._who === who) return;
  w._who = who; w.innerHTML = who ? `<i></i><span data-full>${esc(who)}</span>` : "";
}
function lineEl(e, v, draft = false) {   // строка: время, кто, текст (текст – отдельно, чтобы проявлялся)
  const d = document.createElement("div");
  d.className = "say" + (draft ? " draft" : "");
  d.innerHTML = `<time></time><span class="s-who"></span><p class="s-say"></p>`;
  setLine(d, e, v); return d;
}
function setLine(d, e, v) {
  d.dataset.start = e.start; d.firstChild.textContent = hm(e.start);
  if (e.src) d.dataset.from = e.src;
  if (e.voice !== null && e.voice !== undefined) d.dataset.voice = e.voice;
  const w = d.children[1];
  if (v === null || v === undefined) w.style.removeProperty("--v"); else w.style.setProperty("--v", `var(--v${v % 8})`);
  setWho(d, e.who || "");
}
function grow(p, was, text) {   // дописалось – проявляются только новые слова; переписалось – меняется сразу
  if (!was) { p.textContent = ""; soykaUI.say(p, text); }
  else if (text.startsWith(was)) { if (text.length > was.length) soykaUI.say(p, text.slice(was.length)); }
  else p.textContent = text;
}
function liveEvent(e) {
  if (e.kind === "error") { liveOff(e.text); return; }
  if (e.kind === "voices") { setVoices(e); return; }
  const box = $("words"), bottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60, v = voiceOf(e);
  const drafts = [...$("liveDrafts").children].filter(x => x.dataset.from === e.src), now = drafts.find(x => !x._wait);
  if (e.kind === "final") {   // свой черновик – ждущий с ближайшим началом: следующая фраза того же источника могла начаться раньше
    const mine = drafts.filter(x => x._wait && Math.abs(+x.dataset.start - e.start) < 2).sort((a, b) => Math.abs(+a.dataset.start - e.start) - Math.abs(+b.dataset.start - e.start))[0];
    const list = $("liveFinals"), d = mine || lineEl(e, v), was = mine ? mine._text : "";
    if (mine) { clearTimeout(mine._wait); setLine(d, e, v); }
    d.classList.remove("draft");
    const after = [...list.children].find(x => +x.dataset.start > e.start);   // микрофон закрепляется чуть позже
    list.insertBefore(d, after || null);
    grow(d.lastChild, was, e.text);
  } else if (e.kind === "partial") {
    if (!e.text) {   // пустой черновик приходит перед закреплённой фразой: черновик ждёт её, чтобы потемнеть на месте
      if (now) now._wait = setTimeout(() => { if (now.classList.contains("draft")) { now.remove(); renderLiveMode(); } }, 6000);   // эхо не закрепится
    } else {
      const d = now || $("liveDrafts").appendChild(lineEl(e, v, true));
      if (now) setLine(d, e, v);
      grow(d.lastChild, d._text || "", e.text); d._text = e.text;
    }
  }
  renderLiveMode();
  if (bottom) box.scrollTop = box.scrollHeight;   // прокрутка – только если не листали вверх
}
function liveOff(why) {   // текст на ходу выключился сам: модель не загрузилась, сломался, не успевает
  $("liveOn").checked = false; localStorage.setItem("soyka-live", "0");
  $("liveNote").textContent = tr(why); dropDrafts(); renderLiveMode();
}
function clearLive() { liveHidden = false; $("liveFinals").innerHTML = ""; dropDrafts(); renderLiveMode(); }
function dropDrafts() { $("liveDrafts").innerHTML = ""; }

// ---------------------------------------------------------------- участники записи (боковая колонка)
// появляются сами (по голосу: из «Людей» с именем, иначе «Спикер N»), их можно добавить заранее,
// переименовать (двойной щелчок), объединить (перетащить на другого), убрать, пока не говорили
let ppRows = [], ppOn = true, ppDrag = null;
async function loadPP() { applyPP(await api.live_people()); }
function applyPP(r) {
  if (!r) return;
  if (r.error) toast(r.error, true);
  ppRows = r.rows || []; ppOn = r.voices !== false;
  if (r.labels) setVoices(r);
  renderPP();
}
const PP_TIP = T("Двойной щелчок – переименовать, перетащить на другого – объединить");
function renderPP() {
  const box = $("ppList");
  $("pp").hidden = !ppOn;
  if (box.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;   // правят имя
  box.innerHTML = ppRows.map(r => `<span class="s-person${r.named ? "" : " unnamed"}${r.fixed ? " fixed" : ""}" style="--v:var(--v${r.id % 8})" data-id="${r.id}"`
      + `${r.fixed ? "" : ` draggable="true" data-tip="${PP_TIP}"`}><i></i><span${r.fixed ? " data-full" : ""}>${esc(r.label)}</span>`
      + `${r.me ? `<span class="s-help">${T`вы`}</span>` : ""}${!r.fixed && !r.phrases ? `<button data-tip="${T`Убрать`}" aria-label="${T`Убрать ${esc(r.label)}`}">${I("x")}</button>` : ""}</span>`).join("");
}
const ppKnown = () => (voices || []).map(p => p.name).filter(n => !ppRows.some(r => r.label === n));   // сохранённые голоса, которых здесь ещё нет
soykaUI.suggest($("ppAdd"), ppKnown, async name => { $("ppAdd").value = ""; applyPP(await api.live_add(name)); });
$("ppAdd").onkeydown = async e => {
  const name = e.target.value.trim();
  if (e.key === "Enter" && name) { e.target.value = ""; applyPP(await api.live_add(name)); }
};
const ppChip = e => e.target.closest("#ppList .s-person");
$("ppList").addEventListener("click", async e => {
  const x = e.target.closest("button"), chip = ppChip(e);
  if (x && chip) applyPP(await api.live_remove(+chip.dataset.id));
});
$("ppList").addEventListener("dblclick", e => {
  const chip = ppChip(e);
  if (!chip || chip.classList.contains("fixed") || e.target.closest("button")) return;
  const r = ppRows.find(r => r.id === +chip.dataset.id), nm = chip.querySelector("span:not(.s-help)");
  chip.draggable = false; delete chip.dataset.tip;
  nm.innerHTML = `<input maxlength="200" spellcheck="false" aria-label="${T`Имя участника`}">`;
  const inp = nm.querySelector("input");
  inp.value = r && r.named ? r.label : ""; inp.focus(); inp.select();
  let done = false;
  const finish = async ok => {
    if (done) return; done = true; hide();
    const v = inp.value.trim();
    inp.blur();
    if (ok && v && (!r || v !== r.label)) applyPP(await api.live_rename(+chip.dataset.id, v)); else renderPP();
  };
  const hide = soykaUI.suggest(inp, ppKnown, name => { inp.value = name; finish(true); });
  inp.onkeydown = e => { if (e.key === "Enter") finish(true); if (e.key === "Escape") { e.stopPropagation(); finish(false); } };
  inp.onblur = () => finish(true);
});
$("ppList").addEventListener("dragstart", e => {
  const chip = ppChip(e);
  if (!chip || chip.classList.contains("fixed")) return;
  ppDrag = +chip.dataset.id; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", "");
});
$("ppList").addEventListener("dragover", e => {
  const chip = ppChip(e);
  if (ppDrag === null || !chip || +chip.dataset.id === ppDrag) return;
  e.preventDefault();
  document.querySelectorAll("#ppList .over").forEach(c => c !== chip && c.classList.remove("over"));
  chip.classList.add("over");
});
$("ppList").addEventListener("dragleave", e => { const chip = ppChip(e); if (chip && !chip.contains(e.relatedTarget)) chip.classList.remove("over"); });
$("ppList").addEventListener("drop", async e => {
  const chip = ppChip(e), src = ppDrag;
  ppDrag = null;
  if (src === null) return;
  e.preventDefault(); e.stopPropagation();   // дальше – обработчик программы на document: он принял бы участника за файл
  if (chip && +chip.dataset.id !== src) applyPP(await api.live_merge(src, +chip.dataset.id));
});
addEventListener("drop", e => {   // участника отпустили мимо других участников: ничего не делать
  if (ppDrag === null || [...e.dataTransfer.types].includes("Files") || e.target.closest && e.target.closest("#ppList")) return;
  e.preventDefault(); e.stopImmediatePropagation(); ppDrag = null;
}, true);
addEventListener("dragend", () => { ppDrag = null; document.querySelectorAll("#ppList .over").forEach(c => c.classList.remove("over")); }, true);   // плашку могли перерисовать на лету
function setVoices(e) {
  if (e.rows && e.kind === "voices") { ppRows = e.rows; renderPP(); }
  voiceLabels = e.labels || {};
  document.querySelectorAll("#liveFinals .say[data-voice]").forEach(d => {
    const t = voiceLabels[d.dataset.voice];
    if (t !== undefined) setWho(d, t);
  });
}

// ---------------------------------------------------------------- «Я»: имя пользователя
let meFirst = false, meDone = false;
function askMe(first) {   // first – первый запуск: «Пропустить»; потом – из «Людей», «Отмена»
  meFirst = first; meDone = false;
  $("helloT").textContent = first ? T("Как вас зовут?") : T("Ваше имя");
  $("helloNo").textContent = first ? T("Пропустить") : T("Отмена");
  $("helloIn").value = ""; helloBad("");
  $("hello").showModal(); $("helloIn").focus();
}
function helloBad(text) { $("helloErr").textContent = tr(text); $("helloIn").parentNode.classList.toggle("bad", !!text); if (text) $("helloIn").focus(); }
async function saveMe(name, sure = false) {
  const r = await api.set_me(name, sure);
  if (r.confirm) {   // вопрос вместо окна, а не поверх него
    meDone = true; $("hello").close();
    if (await ask(r.confirm, T("Да, мой"), "", false)) return saveMe(name, true);
    meDone = false; $("hello").showModal(); helloBad(T("Выберите другое имя")); $("helloIn").select(); return;
  }
  if (r.error) { if (!$("hello").open) $("hello").showModal(); meDone = false; return helloBad(r.error); }
  meDone = true; $("hello").close(); setPeople(r.people); refresh();
}
$("helloOk").onclick = () => { const v = $("helloIn").value.trim(); v ? saveMe(v) : helloBad(T("Введите имя")); };
$("helloNo").onclick = () => $("hello").close();
$("helloIn").oninput = () => helloBad("");
$("helloIn").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); $("helloOk").click(); } };
$("hello").addEventListener("close", () => { if (meFirst && !meDone) { meDone = true; saveMe(""); } });   // «Пропустить» и Esc: больше не спрашивать

// ---------------------------------------------------------------- вкладки «Правки»
// по вкладке на расшифровку (запись и модель), как в браузере: «Правки» у уже открытой – переход к ней; редактор – ui/review.js,
// черновик – файлом у результата, звук – общим плеером (в правках у него лента: кто когда говорит)
const rvs = new Map();   // ключ вкладки (запись и модель) -> {id – этот ключ, rec – id записи, tag, ed, el, side, tab, title, status, onTime, savedEdits, draftTimer, draftBody}
let rv = null;   // показанная сейчас
let rvDraftChain = Promise.resolve();
function draftOp(id, body) {   // запись и удаление черновика – строго по очереди: удалённый не вернётся
  const op = rvDraftChain.then(() => api.review_draft(id, body)).then(err => { if (err) toast(err, true); return !err; }, () => false);
  rvDraftChain = op;
  return op;   // -> записалось ли
}
const rvDirty = x => !!x.ed && (x.ed.dirty || x.ed.typed);
async function openReview(it, tag) {
  const open = [...rvs.values()].find(x => x.rec === it.id && x.tag === tag);
  if (open) return showReview(open.id);
  const r = await api.review_open(it.id, tag);
  if (r.error) return toast(r.error, true);
  if (rvs.has(r.id)) return showReview(r.id);   // пока открывалась, щёлкнули ещё раз
  const x = {id: r.id, rec: it.id, tag, ed: null, el: document.createElement("div"), side: document.createElement("div"), tab: document.createElement("span"),
    title: `${r.title} – ${modelTitle(tag)}`, name: r.title, status: "", onTime: null, savedEdits: -1, draftTimer: null, draftBody: undefined};
  x.el.hidden = x.side.hidden = true;
  $("rvEditors").append(x.el); $("rvVoices").append(x.side);
  x.tab.className = "etab s-cell";
  x.tab.innerHTML = `<button role="tab" aria-selected="false"><span data-full>${esc((it.reviews || []).length > 1 ? x.title : r.title)}</span></button><button class="s-tab-x" data-tip="${T`Закрыть правки`}" aria-label="${T`Закрыть правки`}">${I("x")}</button>`;
  x.tab.firstChild.onclick = () => showReview(x.id);
  x.tab.lastChild.onclick = () => closeReview(x.id);
  x.tab.onauxclick = e => { if (e.button === 1) closeReview(x.id); };   // средней кнопкой, как в браузере
  $("tabs").append(x.tab);
  soykaUI.move(x.tab, {opacity: [0, 1]}, {duration: 250, easing: "ease-out"});
  rvs.set(x.id, x);
  mountReview(x, r);
  showReview(x.id);
}
function mountReview(x, r) {
  x.onTime = null;
  const shown = rv === x && tabNow === "t-review";
  if (x.ed) x.ed.destroy();   // правки применены – прежний редактор со своими клавишами не нужен
  x.ed = null;
  x.ed = SoykaReview.create(x.el, x.side, r.data, {
    draft: r.draft,
    saveDraft: d => draftSoon(x, d),
    play: (a, b) => { playRange(x.rec, a, b); pl.byReview = false; },
    pause: () => { if (pl.id === x.rec) audioEl.pause(); },
    playing: () => pl.id === x.rec && playing(),
    onTime: cb => { x.onTime = cb; },
    status: t => { x.applyMsg = false; rvStatus(x, t); },
    changed: () => { if (x.ed && rv === x) drawRvBar(); },
    people: () => (voices || []).map(p => p.name),
  });
  if (shown) { x.ed.show(true); drawRvBar(); }
}
function rvStatus(x, t) {   // строка над текстом: модель – что сейчас
  x.status = t = tr(t);
  if (rv !== x) return;
  $("rvModel").textContent = modelTitle(x.tag) + (t ? " – " : ""); $("rvSay").textContent = t;
}
function drawRvBar() {   // кнопки над текстом: отмена, «Применить»; лента в плеере
  const x = rv;
  if (!x || !x.ed) return;
  $("rvUndo").disabled = !x.ed.canUndo; $("rvRedo").disabled = !x.ed.canRedo; $("rvFlag").disabled = !x.ed.flagged;
  $("rvSave").disabled = !!x.saving || !rvDirty(x);
  drawLane();
}
let laneTalk = null;   // кто когда говорит – [с, по, номер цвета] по порядку; не в правках – ничего
function drawLane() {   // лента плеера; в правках этой записи цвет листьев – кто говорит
  if (!$("player").dataset.ready) return;   // player.js ещё не загружен
  const on = tabNow === "t-review" && !!rv && !!rv.ed && pl.id === rv.rec;
  plBox.classList.toggle("laned", on);
  laneTalk = on ? rv.ed.lane() : null; drawStrip();
}
function showReview(id) {
  const x = rvs.get(id), here = tabNow === "t-review";
  if (rv && rv !== x && here) rv.ed.show(false);
  rv = x;
  for (const y of rvs.values()) { y.el.hidden = y !== rv; y.side.hidden = y !== rv; }
  $("t-review").setAttribute("aria-label", T("Правки: ") + x.name);
  rvStatus(x, x.status);
  showTab("t-review");
  x.ed.show(true); drawRvBar();
  x.tab.scrollIntoView({inline: "nearest"});
  // плеер – этой записи, на паузе, пока ничего другого не играет; уйдёте из правок, не послушав, – уберётся
  const it = snap && snap.items.find(y => y.id === x.rec);
  if (it && pl.id !== x.rec && !playing()) { loadSource(it, false, 0, null, false).then(drawLane); pl.byReview = true; }   // pl – уже новый; послушают реплику – будет другой
}
function leaveReview() {   // ушли на «Записи» или «Диктофон»
  if (rv && rv.ed) rv.ed.show(false);
  if (pl.byReview && !playing()) closePlayer();
}
function draftSoon(x, d) {   // правки идут подряд: файл – не чаще раза в полсекунды; null – сразу
  clearTimeout(x.draftTimer);
  x.draftBody = d ? JSON.stringify(d) : null;
  if (!d) return flushDraft(x);
  x.draftTimer = setTimeout(() => flushDraft(x), 500);
}
function flushDraft(x) {
  clearTimeout(x.draftTimer);
  const body = x.draftBody; x.draftBody = undefined;
  if (body === undefined) return rvDraftChain;
  const n = x.ed.edits;
  return draftOp(x.id, body).then(ok => {   // видно, что правки не пропадут, хоть их ещё не применили
    // только поверх счётчика правок: сообщение о применении не затирать
    if (ok && body && rvs.get(x.id) === x && x.ed && x.ed.edits === n && !x.applyMsg && x.status.startsWith(T`правок: ${""}`)) rvStatus(x, T`правок: ${n}, черновик сохранён ${clock(new Date())}`);
  });
}
async function leaving() {   // окно закрывается и ждёт: правки, набранные только что, – в черновики
  try {
    for (const x of rvs.values()) if (x.ed) { x.ed.finish(); flushDraft(x); }
    await rvDraftChain;
  } finally { api.leave(); }
}
async function saveReview(x = rv) {
  if (!x || !x.ed || x.saving) return false;   // ещё применяется: закрывать рано
  if (!rvDirty(x)) return true;   // применять нечего: второй раз те же голоса легли бы в профили ещё раз
  const out = x.ed.payload(), n = x.ed.edits, b = $("rvSave");
  if (!x.ed.dirty) return true;   // дописанный текст вернул всё как было
  x.saving = true; drawRvBar();
  b.style.minWidth = b.offsetWidth + "px";   // со значком вместо надписи кнопка уже – соседние не должны съезжать
  b.innerHTML = I("loader-circle", "s-spin"); b.setAttribute("aria-label", T("Применяются правки")); rvStatus(x, T("Применяются правки…"));
  let r;
  try {
    await flushDraft(x);
    r = await api.review_save(x.id, JSON.stringify(out, null, 1));
  } catch (e) { r = {ok: false, text: String(e.message || e)}; }
  finally { x.saving = false; b.textContent = T("Применить"); b.removeAttribute("aria-label"); b.style.minWidth = ""; }
  x.applyMsg = true;   // сообщения о применении не затирать временем черновика
  if (!r.ok) { rvStatus(x, r.text); drawRvBar(); return false; }
  x.savedEdits = n; x.ed.applied();
  rvStatus(x, r.text);
  if (x.ed.edits !== n) x.ed.keepDraft();   // правили, пока сохранялось: черновик (прежний убран) – заново
  drawRvBar();
  return true;
}
async function reviewEvent(e) {
  const x = rvs.get(e.id);
  if (e.text) e.text = e.text.replace(/^(Сохранено и применено )\d\d:\d\d/, (_, s) => s + clock(new Date()));   // время – как принято в языке окна
  if (e.askNamesakes) askNamesakes(e.askNamesakes, e.id);
  if (!x) {   // правки этой записи уже закрыты: итог – всплывающим сообщением
    if (!e.askNamesakes && e.done != null) toast(e.text, !!e.failed);
    return;
  }
  if (e.failed) { x.savedEdits = -1; x.ed.failed(); }   // не применились: правки снова не применены, черновик – вернуть
  if (e.text) { x.applyMsg = true; rvStatus(x, e.text); }
  // правили, пока применялось (или не применились): черновик – заново, к пересобранной странице
  if (e.done != null && x.ed.edits && x.ed.edits !== x.savedEdits) x.ed.keepDraft();
  if (e.done && x.ed.edits === x.savedEdits) {   // правки применены, после сохранения не правили: расшифровка – заново
    const r = await api.review_open(x.rec, x.tag);
    if (r.error || rvs.get(x.id) !== x) return;
    mountReview(x, r);
    rvStatus(x, e.text);
  }
}
async function closeReview(id) {   // -> true, если закрыли
  const x = rvs.get(id);
  if (!x) return true;
  if (rvDirty(x)) {
    if (rv !== x || tabNow !== "t-review") showReview(id);   // спрашивают про эту – её и видно
    const how = await ask3(T("Применить правки?"), T("Черновик подхватится, когда снова откроете запись"), T("Оставить черновиком"), T("Применить"));
    if (!how || (how === "yes" && !await saveReview(x))) return false;
    if (how === "mid") x.ed.payload();   // недописанный текст – в черновик
  }
  await flushDraft(x);   // «оставить черновиком»: подхватится при следующем открытии
  if (rvs.get(id) !== x) return true;
  api.review_close(id);
  const here = rv === x && tabNow === "t-review", k = [...rvs.keys()].indexOf(id);
  rvs.delete(id); x.ed.destroy(); x.el.remove(); x.side.remove(); x.tab.remove();
  if (rv === x) {   // закрыли показанную: соседняя вкладка правок, иначе очередь
    rv = null;
    const rest = [...rvs.values()], next = rest[k] || rest[k - 1];
    if (here) next ? showReview(next.id) : showTab("t-queue");
  }
  placeTabs();
  return true;
}
$("rvSave").onclick = () => saveReview();
$("rvUndo").onclick = () => { if (rv) rv.ed.undo(); };
$("rvRedo").onclick = () => { if (rv) rv.ed.redo(); };
$("rvFind").onclick = () => { if (rv) rv.ed.find("find"); };
$("rvFlag").onclick = () => { if (rv) rv.ed.nextFlag(); };
$("rvMore").onclick = e => {
  const x = rv;
  if (!x) return;
  soykaUI.pop(e.currentTarget, [{icon: "folder-open", text: T("Открыть папку"), id: "folder"}, "-", {icon: "rotate-ccw", text: T("Сбросить правки"), danger: true, id: "reset"}], {pick: async (t, o) => {
    if (o.id === "folder") return toast(await api.open_folder(x.rec, x.tag), true);
    if (await soykaUI.ask(T("Сбросить все правки?"), T("Расшифровка станет такой, как была до них"), T("Сбросить")) && rvs.get(x.id) === x) x.ed.reset();
  }});
};
$("rvCopy").onclick = e => { const b = e.target.closest("button"); if (b && rv) COPY_DO[b.dataset.do](b, rv.rec, rv.tag); };

// ---------------------------------------------------------------- копирование расшифровки: значок повторяет последний выбор, стрелка – меню
const copying = {mode: "text", prompt: ""};   // prompt пуст – наш, на языке программы. Хранится в settings.json
const canCopy = () => !!api && !!api.result_text;   // может не быть у программы, открывшей страницу
const ownPrompt = () => [T("Составь краткое содержание встречи по расшифровке ниже"), "",
  T("1. О чём была встреча: 2–3 предложения"), T("2. Решения"), T("3. Задачи: что сделать, кто отвечает, срок"), T("4. Открытые вопросы"), "",
  T("У каждого пункта укажи время из расшифровки. Если ответственный или срок не названы, так и напиши, ничего не додумывай"),
  T("Расшифровка сделана автоматически, в словах и именах возможны ошибки. Очевидные исправляй по смыслу, сомнительные места отметь"),
  T("Пиши на том языке, на котором шла встреча")].join("\n");
const copyWays = () => [{icon: "copy", text: T("Скопировать текст"), mode: "text"}, {icon: "copy-plus", text: T("Скопировать с промптом"), mode: "prompt"}];
function copyHtml(tag = "") {
  const w = copyWays().find(w => w.mode === copying.mode), at = `data-tag="${esc(tag)}"`;
  return `<button class="s-btn ghost icon" data-do="copy" ${at} data-tip="${w.text}" aria-label="${w.text}">${I(w.icon)}</button>`
    + `<button class="s-btn ghost icon" data-do="copies" ${at} aria-label="${T`Что копировать`}" aria-haspopup="menu" aria-expanded="false">${I("chevron-down")}</button>`;
}
function drawCopy() { $("rvCopy").hidden = !canCopy(); $("rvCopy").innerHTML = copyHtml(); }
async function saveCopy(changes) {
  Object.assign(copying, changes);
  drawCopy(); drawQueue();
  try { await api.set_copy(changes); }
  catch (e) { toast(T`Выбор не сохранился, до закрытия программы он действует: ${e.message || e}`, true); }
}
async function copyResult(id, tag) {
  const x = [...rvs.values()].find(r => r.rec === id && r.tag === tag), busy = x && x.saving;   // дальше, пока правки применяются, откажет сама программа: вкладку могли уже закрыть
  if (busy || (x && rvDirty(x))) return toast(busy ? T("Правки ещё применяются, скопируйте чуть позже") : T("Сначала примените правки: без этого скопируется прежний текст"));
  const mode = copying.mode, r = await api.result_text(id, tag);
  if (r.error) return toast(r.error, true);
  try { await navigator.clipboard.writeText(mode === "prompt" ? `${copying.prompt || ownPrompt()}\n\n${r.text}` : r.text); }
  catch { return toast(T("Не удалось скопировать: буфер обмена занят, повторите"), true); }
  toast(mode === "prompt" ? T("Текст с промптом скопирован") : T("Текст скопирован"));
}
const COPY_DO = {
  copy: (b, id, tag) => copyResult(id, tag),
  copies: (b, id, tag) => soykaUI.pop(b, [...copyWays().map(w => ({...w, noteIcon: w.mode === copying.mode ? "check" : ""})), "-", {icon: "pencil", text: T("Изменить промпт"), edit: true}], {pick: async (t, o) => {
    if (o.edit) return editPrompt();
    if (o.mode !== copying.mode) await saveCopy({mode: o.mode});
    copyResult(id, tag);
  }}),
};
function editPrompt() {   // щелчок мимо окна не закрывает: набранное пропало бы
  const d = document.createElement("dialog"), own = ownPrompt();
  d.className = "s-dialog s-app prompt";
  d.innerHTML = `<h2>${T`Промпт`}</h2><p>${T`Копируется перед текстом расшифровки`}</p><textarea class="s-area s-scroll" rows="13" maxlength="20000" spellcheck="false" aria-label="${T`Промпт`}"></textarea>`
    + `<footer class="three"><button class="s-btn" value="own">${T`Вернуть исходный`}</button><button class="s-btn" value="">${T`Отмена`}</button><button class="s-btn primary" value="yes">${T`Сохранить`}</button></footer>`;
  document.body.append(d);
  const f = d.querySelector("textarea"), back = d.querySelector("[value=own]");
  f.value = copying.prompt || own;
  (f.oninput = () => { back.disabled = f.value.trim() === own; })();
  d.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b === back) { f.value = own; f.oninput(); return f.focus(); }
    d.close(b.value);
  };
  d.onclose = () => {
    const text = f.value.trim();
    if (d.returnValue === "yes") saveCopy({prompt: text === own ? "" : text});   // пустой – снова исходный
    setTimeout(() => d.remove(), 220);
  };
  d.showModal(); f.setSelectionRange(0, 0); f.focus(); f.scrollTop = 0;
}
$("help").addEventListener("beforetoggle", e => {   // справка – под «?», правым краем к ней; в узком окне – к краю текста, чтобы не закрыть время и имена
  if (e.newState !== "open") return;
  const r = $("rvHelp").getBoundingClientRect(), text = [...document.querySelectorAll("#rvEditors .s-say")].find(x => x.offsetWidth), page = $("rvEditors").getBoundingClientRect();
  const left = Math.max(16, text && r.right - 460 < text.getBoundingClientRect().left - 12 ? page.right - 460 : r.right - 460);
  e.target.style.top = r.bottom + 6 + "px"; e.target.style.left = left + "px"; e.target.style.transformOrigin = `${r.left + r.width / 2 - left}px 0`;
});
soykaUI.suggest($("voiceAdd"), () => rv && rv.ed ? voices.map(p => p.name).filter(n => !rv.ed.people.includes(n)) : [],   // сохранённые голоса, которых здесь ещё нет
  name => { $("voiceAdd").value = ""; if (rv && rv.ed) rv.ed.addVoice(name); });
$("voiceAdd").onkeydown = e => { const v = e.target.value.trim(); if (e.key === "Enter" && v && rv) { rv.ed.addVoice(v); e.target.value = ""; } };
document.addEventListener("keydown", e => {   // Ctrl+S во вкладке правок – «Применить»
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.code !== "KeyS" || !rv || tabNow !== "t-review") return;
  e.preventDefault();
  if (e.repeat || document.querySelector("dialog[open]")) return;   // открыт вопрос – не применять поверх
  saveReview();
});

// ---------------------------------------------------------------- ход: волны, лента плеера, звучащее слово
// Ход распознавания – каждый кадр экрана (но не чаще 72 раз в секунду), остальное 24–40 раз в секунду, и только то, что на экране; ничего не идёт – почти спит.
// Под настройками волну не видно, а размытие над ней стоило бы дорого
let beatAt = 0;
function beat(t) {
  if (t - beatAt < 12) return requestAnimationFrame(beat);
  const dt = Math.min(1, (t - beatAt) / 1000), q = tabNow === "t-queue", it = snap && itemOf(snap.running), run = q && !!it && !snap.paused && !snap.stopping, hears = playing();
  const covered = document.querySelector("dialog[open]"), busy = tabNow === "t-rec" || rec.recording || hears || over > 0 || run;
  if (run && !over && !covered && !calmNow()) requestAnimationFrame(beat); else setTimeout(() => requestAnimationFrame(beat), !busy ? 160 : q && !rec.recording ? 42 : 24);
  beatAt = t;
  if (rec.recording || tabNow === "t-rec") glass.deck(tabNow === "t-rec" && !covered ? $("tape") : null, dt, rec.recording, ["mic", "sys"].map(s => rec.recording && rec.on[s] ? meter(rec.levels[s] || 0) : 0));
  if (hears && !covered) hearNow();
  if (over && !calmNow()) drawHush(t);
  if (!run || over || covered) return;
  drawBig();
  const dot = !calmNow() && document.querySelector(".now .run>i"); if (dot) dot.style.opacity = (.68 + .32 * Math.cos(t / 255)).toFixed(2);
}
addEventListener("load", () => requestAnimationFrame(beat));

// голос под именем не похож на сохранённый: тот же человек или другой с тем же именем
function askNamesakes(list, id) {
  document.querySelectorAll("dialog.same-ask").forEach(d => d.close());
  const d = document.createElement("dialog");
  d.className = "s-dialog s-app same-ask";
  d.innerHTML = `<h2>${T`Кто это?`}</h2>` + list.map((u, i) => `<div class="same" data-name="${esc(u.name)}"><p>${T`Голос «${esc(u.name)}» не похож на сохранённый голос с этим именем`}</p>`
      + `<div class="s-seg" role="group" aria-label="${T`Кто это`}"><i class="s-mark" style="opacity:0"></i><button aria-pressed="false" data-a="same">${T`Тот же человек`}</button><button aria-pressed="false" data-a="other">${T`Другой человек`}</button></div>`
      + `<div class="s-input" hidden><input placeholder="${T`Имя`}" aria-label="${T`Новое имя для «${esc(u.name)}»`}" maxlength="200" spellcheck="false"></div></div>`).join("")
    + `<div class="s-help err" role="alert"></div><footer><button class="s-btn" data-x>${T`Позже`}</button><button class="s-btn primary" data-ok>${T`Готово`}</button></footer>`;
  document.body.append(d);
  const err = d.querySelector(".err");
  d.onclick = async e => {
    const b = e.target.closest("button");
    if (!b) return;
    const q = b.closest(".same");
    if (b.dataset.a) {
      q.dataset.a = b.dataset.a; soykaUI.choose(b); q.querySelector(".s-mark").style.opacity = 1;
      const f = q.querySelector("input"); f.parentNode.hidden = b.dataset.a !== "other"; err.textContent = "";
      if (b.dataset.a === "other") f.focus();
      return;
    }
    if (b.dataset.x !== undefined) return d.close();
    const answers = {};
    for (const s of d.querySelectorAll(".same")) {
      const name = s.dataset.name, v = s.querySelector("input").value.trim();
      if (!s.dataset.a) { err.textContent = T`«${name}»: тот же человек или другой?`; return; }
      if (s.dataset.a === "other" && (!v || v === name)) { err.textContent = T`Другое имя для «${name}»`; return; }
      answers[name] = s.dataset.a === "other" ? v : "";
    }
    const r = await api.review_namesakes(id, answers);
    if (!r.ok) { err.textContent = tr(r.text); return; }
    d.close();
    const x = rvs.get(id);
    if (x) { x.ed.rename(answers); rvStatus(x, r.text); }   // имена уже в файле правок
    else toast(r.text);
  };
  d.addEventListener("input", () => { err.textContent = ""; });
  d.addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches("input")) { e.preventDefault(); d.querySelector("[data-ok]").click(); } });
  d.onclose = () => setTimeout(() => d.remove(), 220);
  d.showModal();
}
