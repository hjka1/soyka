"use strict";
const $ = id => document.getElementById(id);
const LANG_NAMES = {auto: "Автоматически", ru: "Русский", en: "Английский", uk: "Украинский", be: "Белорусский",
  kk: "Казахский", ky: "Киргизский", uz: "Узбекский", tg: "Таджикский", tk: "Туркменский", az: "Азербайджанский",
  hy: "Армянский", ka: "Грузинский", tt: "Татарский", ba: "Башкирский", de: "Немецкий", fr: "Французский",
  es: "Испанский", it: "Итальянский", pt: "Португальский", nl: "Нидерландский", pl: "Польский", ro: "Румынский",
  cs: "Чешский", tr: "Турецкий", he: "Иврит", ar: "Арабский", zh: "Китайский", ja: "Японский", ko: "Корейский"};

let api = null, info = null, snap = null, voices = [];
let live = {};             // id -> {stages, index, frac, what}: прогресс записи в работе
let fatalText = "";       // почему очередь не пошла (модель не загрузилась): висит внизу до следующего «Начать»
let statusText = "";      // последнее сообщение status.py: скачивание, загрузка модели
let renameErr = {};        // id -> {msg, busy, name}: ошибка переименования, пока её не закрыли
let editing = null, dragId = null, dragPerson = null, shownSettingsError = "", defaultKey = "";

const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const hms = s => { s = Math.max(0, Math.round(s || 0)); return [s / 3600 | 0, (s % 3600) / 60 | 0, s % 60].map(v => String(v).padStart(2, "0")).join(":"); };
const ms = s => { s = Math.max(0, Math.round(s || 0)); return s >= 3600 ? hms(s) : `${s / 60 | 0}:${String(s % 60).padStart(2, "0")}`; };
function plural(n, a, b, c) { n = Math.abs(n) % 100; if (n > 10 && n < 20) return c; n %= 10; return n === 1 ? a : n >= 2 && n <= 4 ? b : c; }
function toast(msg) { if (!msg) return; const t = $("toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 3500); }
// вопрос с двумя кнопками своим окном: системный confirm() показывает заголовком адрес страницы (127.0.0.1)
let askDone = null;
function ask(title, yes, text = "") {   // -> Promise: согласились ли
  if (askDone) askDone(false);
  $("askTitle").textContent = title; $("askText").textContent = text; $("askText").hidden = !text;
  $("askYes").textContent = yes; $("askDlg").hidden = false; $("askYes").focus();
  return new Promise(resolve => { askDone = ok => { askDone = null; $("askDlg").hidden = true; resolve(ok); }; });
}
$("askYes").onclick = () => askDone && askDone(true);
$("askNo").onclick = () => askDone && askDone(false);
document.addEventListener("keydown", e => {   // Escape – отмена; остальные клавиши под вопросом ничего не делают
  if (!askDone) return;
  e.stopPropagation();
  if (e.key === "Escape") { e.preventDefault(); askDone(false); }
}, true);
const split = n => { const i = n.lastIndexOf("."); return i > 0 ? [n.slice(0, i), n.slice(i)] : [n, ""]; };

// ---------------------------------------------------------------- события из Python
window.sayso = {
  event(e) {
    const id = e.id;
    switch (e.type) {
      case "start": live[id] = {stages: [], index: 0, frac: 0, what: ""}; refresh(); break;
      case "stages": if (live[id]) live[id].stages = e.stages; break;
      case "stage": if (live[id]) Object.assign(live[id], {index: e.index, frac: 0, what: ""}); renderRunning(); break;
      case "progress": if (live[id]) Object.assign(live[id], {frac: e.frac, what: e.what}); renderRunning(); break;
      case "status": statusText = e.text; renderStatus(); break;
      case "loading": fatalText = ""; statusText = "Загрузка модели в память…"; renderStatus(); refresh(); break;
      case "loaded": statusText = ""; renderStatus(); break;
      case "done": delete live[id]; refresh(); loadPeople(); break;   // распознавание могло пополнить голоса
      case "skipped": delete live[id]; refresh(); break;
      case "stopped": delete live[id]; toast("Остановлено " + e.text); refresh(); break;
      case "error": delete live[id]; toast("Ошибка: " + e.text); refresh(); break;
      case "fatal": statusText = ""; fatalText = e.text; renderStatus(); refresh(); break;
      case "rename_error": toast(e.text); refresh(); break;
      case "queue": toast(e.message); refresh(); break;
      case "people": loadPeople(); break;
      case "devices": api.info().then(i => { info = i; renderOptions(); }); break;
      case "models": downloading = ""; statusText = ""; renderStatus(); toast(e.text); loadModels(); refresh(); break;
      case "applied": recFinal = ""; refresh(); break;   // правки применены: готовый текст – заново
      case "live": liveEvent(e); break;
      case "review": reviewEvent(e); break;
      case "live_loaded": if (/^Загрузка модели/.test(statusText) && !(snap && snap.busy)) { statusText = ""; renderStatus(); } break;
      case "paused": case "resumed": case "renamed": case "idle": refresh(); break;
    }
  },
};

window.addEventListener("pywebviewready", async () => {
  api = window.pywebview.api;
  api.review_close();   // окно перезагрузилось: вкладки правок нет
  await Promise.all([refresh(), loadPeople(), loadSettings(), loadModels(), loadRec()]);
  const me = await api.me();
  if (!me.asked) askMe(true);   // первый запуск: «Как вас зовут?»
  info = await api.info();   // проверка видеокарт – несколько секунд
  renderThreads(); renderDefaultModel(); renderOptions(); render();   // названия моделей в карточках
});

async function refresh() {
  if (!api) return;
  snap = await api.snapshot();
  render();
}
async function loadPeople() { voices = await api.people(); renderPool(); renderVoices(); }

// ---------------------------------------------------------------- вкладки
function showTab(id) {
  document.querySelectorAll("nav button[data-tab]").forEach(x => x.classList.toggle("on",
    x.dataset.tab === id && (id !== "t-review" || (rv && x.dataset.rv === rv.id))));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("on", t.id === id));
  // плеер один: в правках – под расшифровкой, иначе – под очередью
  const slot = id === "t-review" ? $("rvPlayerSlot") : $("qlist").parentNode;
  if ($("player").parentNode !== slot) slot === $("rvPlayerSlot") ? slot.appendChild($("player")) : slot.insertBefore($("player"), $("qlist").nextSibling);
  if (id === "t-settings" && api) loadModels();
  if (id === "t-rec" && api && !rec.recording) loadRec();   // микрофон могли подключить
  if (id === "t-queue") fitStatus();
}
document.querySelectorAll("nav button[data-tab]").forEach(b => b.onclick = () => showTab(b.dataset.tab));

// ---------------------------------------------------------------- очередь
const TODO = new Set(["queued", "paused"]);
function render() {
  if (!snap) return;
  renderControls(); renderEstimate(); renderOptions();
  // пока имя редактируется или что-то перетаскивается, список не перестраивается
  if ((editing && $("renIn")) || dragId || dragPerson) return;
  const items = snap.items, left = items.filter(x => TODO.has(x.state) || x.state === "running").length;
  $("qcount").textContent = items.length ? `${items.length} ${plural(items.length, "запись", "записи", "записей")}, к обработке ${left}` : "";
  const list = $("qlist");
  list.classList.toggle("none", !items.length);   // пусто: место для файлов – на всю область
  list.innerHTML = `<div class="drop${items.length ? "" : " solo"}">Перетащите файлы сюда</div>`;
  for (const it of items) list.appendChild(itemEl(it));
  fitStatus(list);
  syncPlayer();
  renderRecJob();
  if (snap.settings_error && snap.settings_error !== shownSettingsError) toast(shownSettingsError = snap.settings_error);
}

function fitStatus(list = $("qlist")) {   // плашки – в один ряд, пока помещаются; колонки у всех записей одной ширины
  if (!$("t-queue").classList.contains("on")) return;   // на скрытой вкладке ширины нулевые: при возврате на неё
  // ширина содержимого в одну строку: сумма плашек (кнопок) и промежутков, а не ширина ячейки
  const natural = (sel, gap) => [...list.querySelectorAll(sel)].map(b => {
    const kids = [...b.children].flatMap(k => k.classList.contains("chips") ? [...k.children] : [k]);
    return kids.reduce((s, k) => s + k.getBoundingClientRect().width, 0) + gap * Math.max(0, kids.length - 1) + 2;   // +2: дробные пиксели
  });
  list.style.setProperty("--status-w", Math.max(200, ...natural(".badges", 4)) + "px");
  list.style.setProperty("--acts-w", Math.max(32, ...natural(".acts", 5)) + "px");   // кнопки – сколько их есть
}
// правила записи считает Python (jobqueue): uses_speakers, people_block – почему участников менять нельзя,
// lost – отмечены, но в готовой расшифровке их нет
function speakersOf(it) { return !!it.uses_speakers; }
function editable(it) { return !it.people_block; }

function itemEl(it) {
  const el = document.createElement("div");
  el.className = `item ${it.state === "running" ? "running" : it.state}`;
  el.dataset.id = it.id;
  const roles = speakersOf(it), can = editable(it);
  const opts = [`<option value="-1" ${it.clusters === -1 ? "selected" : ""}>Авто</option>`, ...Array.from({length: 10}, (_, i) => i + 1).map(n =>
    `<option value="${n}" ${it.clusters === n ? "selected" : ""} ${n < it.people.length ? "disabled" : ""}>${n}</option>`)].join("");
  const fresh = it.clusters > 0 ? it.clusters - it.people.length : 0;
  // спикеры: у готовой – кто говорит в расшифровке, у остальных – кого положили на запись
  const who = it.state === "done" ? (it.found || []).map(p => `<span class="pchip found" title="Говорит в расшифровке">${esc(p)}</span>`).join("")
      + (it.lost || []).map(p => `<span class="pchip lost" title="Отмечен, но в записи его голос не нашёлся">${esc(p)} · не найден</span>`).join("")
    : roles ? it.people.map(p => can
      ? `<span class="pchip">${esc(p)}<button data-rm="${esc(p)}" title="Убрать">✕</button></span>`
      : `<span class="pchip fixed">${esc(p)}</span>`).join("")
    + (fresh > 0 && it.people.length ? `<span class="newp">+ ${fresh} ${plural(fresh, "новый", "новых", "новых")}</span>` : "") : "";
  el.innerHTML = `
    <div class="row">
      <div class="grip" title="Перетащите, чтобы поменять порядок" draggable="${it.state !== "running"}">⋮⋮</div>
      <div class="nm-cell">
        ${nameHtml(it)}
        <div class="sub">${it.duration ? hms(it.duration) : "длина неизвестна"}</div>
      </div>
      <div class="who">${who}</div>
      <div class="ppl ${roles ? "" : "off"}">
        <div class="lbl">Участников</div>
        <select data-a="ppl" ${can ? "" : "disabled"}>${opts}</select>
      </div>
      <div class="status" data-status>${statusHtml(it)}</div>
      <div class="acts">${actsHtml(it)}</div>
    </div>`;
  el.querySelector("[data-a=ppl]").onchange = async e => { toast(await api.set_clusters(it.id, +e.target.value)); refresh(); };
  el.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => { toast(await api.remove_person(it.id, b.dataset.rm)); refresh(); });
  el.querySelectorAll("[data-act]").forEach(b => b.onclick = () => act(it, b.dataset.act, b));
  const pb = el.querySelector("[data-play]"); if (pb) pb.onclick = () => playItem(it);
  renameHandlers(el, it);
  dragHandlers(el, it);
  personDrop(el, it);
  return el;
}

const modelTitle = t => ((info && info.models.find(m => m.key === t)) || {}).title || t;
// распознана другими моделями, а выбранной сейчас – ещё нет: «В очереди» не пишем
function awaitsModel(it) { const r = it.recognized || []; return it.state === "queued" && r.length > 0 && !r.includes(snap.model_key); }
// плашка выбранной модели пунктиром – только пока очередь идёт: записи в работе и ждущим повторного распознавания
function nextModel(it) { return snap.busy && (awaitsModel(it) || (it.state === "running" && !(it.recognized || []).includes(snap.model_key))); }
function recognizedChips(it) {   // на каких моделях запись уже распознана: плашки справа от состояния
  return (it.recognized || []).map(t =>
    `<span class="badge b-model" title="Уже распознана этой моделью">✓ ${esc(modelTitle(t))}</span>`).join("")
    + (nextModel(it) ? `<span class="badge b-next" title="${it.state === "running" ? "Распознаётся этой моделью" : "Ждёт распознавания этой моделью"}">${esc(modelTitle(snap.model_key))}</span>` : "");
}
function statusHtml(it) {
  const s = it.state, chips = recognizedChips(it);
  // плашки моделей – своим блоком справа от состояния: второй ряд встаёт под первой из них
  const line = badge => `<div class="badges">${badge}${chips ? `<div class="chips">${chips}</div>` : ""}</div>`;
  if (s === "done") return line(`<span class="badge b-done">Готово</span>`);
  if (s === "missing") return `<span class="badge b-missing">Нет файла</span><div class="sub">перенесён или удалён</div>`;
  if (s === "error") return line(`<span class="badge b-error">Ошибка</span>`) + `<div class="errtext" title="${esc(it.error)}">${esc(it.error)}</div>`;
  if (s === "unknown") return `<span class="badge">?</span>`;
  if (s === "paused") {
    const frac = it.total ? it.pos / it.total : 0;
    return line(`<span class="badge b-paused">На паузе, ${hms(it.pos)}</span>`) + `<div class="bar"><i style="width:${frac * 100}%"></i></div>`
      + (it.eta ? `<div class="sub">осталось ~${ms(it.eta)}</div>` : "");
  }
  if (s === "running") return runningHtml(it);
  const eta = it.eta ? `<div class="sub" title="${it.eta_basis === "prior" ? "Прикидка: на этой машине прогонов этой модели ещё не было" : ""}">~${ms(it.eta)}${it.eta_basis === "prior" ? " (примерно)" : ""}</div>` : "";
  return line(awaitsModel(it) ? "" : `<span class="badge b-queued" title="${esc(it.note || "")}">В очереди</span>`) + eta;
}

// этап назван один раз – в плашке; под полоской – который он по счёту и где сейчас («фрагменты 5 / 60»)
function runningHtml(it) {
  const l = live[it.id], chips = `<div class="badges"><div class="chips">${recognizedChips(it)}</div></div>`;
  const badge = (text, cls = "b-running") => `<span class="badge stage ${cls}" title="${esc(text)}">${esc(text)}</span>`;
  const name = l && l.stages[l.index] || "", known = !!name;
  const head = snap.stopping ? badge("Останавливаю…", "b-paused") : snap.paused ? badge(known ? `Пауза – ${name}` : "Пауза", "b-paused")
    : badge(known ? name + (l.frac ? ` ${Math.round(Math.min(l.frac, 1) * 100)}%` : "") : "Запуск…");
  if (!known) return head + chips;
  const step = `Этап ${l.index + 1} из ${l.stages.length}${l.what ? " · " + l.what : ""}`;
  return head + `<div class="bar"><i style="width:${(l.index + Math.min(l.frac, 1)) / l.stages.length * 100}%"></i></div>`
    + `<div class="sub step" title="${esc(l.stages.join(" → "))}">${esc(step)}</div>` + chips;
}

function renderRunning() {   // только ячейка записи в работе: события прогресса идут часто
  if (!snap || !snap.running) return;
  const it = snap.items.find(x => x.id === snap.running);
  const cell = document.querySelector(`.item[data-id="${snap.running}"] [data-status]`);
  if (it && cell) cell.innerHTML = runningHtml(it);
  renderNow();
  renderRecJob();
}

// «Правки»: расшифровка у каждой модели своя. Одна – открывается сразу, несколько – кнопка покажет список
function reviewTags(it) {   // какие можно править; выбранной сейчас модели – первой
  const t = it.reviews || [];
  return [...t.filter(x => x === snap.model_key), ...t.filter(x => x !== snap.model_key)];
}
function pageBtn(it, attr) {
  const t = reviewTags(it);
  if (!t.length) return it.state === "done" ? `<button class="small" disabled title="Распознана без спикеров. Включите «Спикеры» и распознайте заново (↻)">Правки</button>` : "";
  return t.length === 1 ? `<button class="small" ${attr}="page" title="Исправить имена, говорящих, слова в расшифровке ${esc(modelTitle(t[0]))}">Правки</button>`
    : `<button class="small" ${attr}="page" aria-haspopup="menu" title="Исправить имена, говорящих, слова. Выберите, в расшифровке какой модели">Правки ▾</button>`;
}
const menu = document.createElement("div");
menu.className = "menu"; menu.hidden = true; menu.setAttribute("role", "menu"); document.body.appendChild(menu);
let menuFor = "";   // id записи, чей список открыт
function closeMenu() { menu.hidden = true; menuFor = ""; }
function reviewMenu(it, btn) {
  if (menuFor === it.id) return closeMenu();   // второй щелчок по кнопке
  menu.innerHTML = reviewTags(it).map(t => `<button role="menuitem" data-tag="${esc(t)}">${esc(modelTitle(t))}${t === snap.model_key ? `<span class="mute">выбрана</span>` : ""}</button>`).join("");
  menu.querySelectorAll("[data-tag]").forEach(b => b.onclick = () => { closeMenu(); openReview(it, b.dataset.tag); });
  menu.hidden = false; menuFor = it.id;
  const r = btn.getBoundingClientRect(), h = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(r.left, innerWidth - menu.offsetWidth - 8)) + "px";
  menu.style.top = (r.bottom + 4 + h > innerHeight - 8 ? r.top - 4 - h : r.bottom + 4) + "px";
  menu.firstElementChild.focus();
}
document.addEventListener("mousedown", e => { if (menuFor && !e.target.closest(".menu,[data-act=page],[data-rj=page]")) closeMenu(); });
document.addEventListener("keydown", e => { if (menuFor && e.key === "Escape") closeMenu(); });
document.addEventListener("scroll", closeMenu, true);   // кнопка уехала бы из-под списка
window.addEventListener("resize", closeMenu);

function actsHtml(it) {
  const s = it.state;
  const rm = `<button class="small danger" data-act="remove" title="Убрать из очереди (файлы остаются)">✕</button>`;
  const page = pageBtn(it, "data-act");
  if (s === "done") return `${page}
    <button class="small" data-act="text">Текст</button><button class="small" data-act="folder">Папка</button>
    <button class="small" data-act="restart" title="Распознать заново: прежний результат заменится только полным">↻</button>${rm}`;
  if (s === "running") return "";
  if (s === "paused") return `${page}<button class="small" data-act="restart" title="Не продолжать с места остановки">Заново</button>${rm}`;
  if (s === "error") return `${page}<button class="small" data-act="retry">Повторить</button>${rm}`;
  return page + rm;
}

async function act(it, a, btn) {
  if (a === "remove") await api.remove(it.id);
  else if (a === "restart") { await api.restart(it.id); toast(it.state === "done" ? "Будет распознана заново" : "Начнётся сначала"); }
  else if (a === "retry") await api.retry(it.id);
  else if (a === "page") { const t = reviewTags(it); return t.length > 1 ? reviewMenu(it, btn) : openReview(it, t[0]); }
  else if (a === "text") toast(await api.open_text(it.id));
  else if (a === "folder") toast(await api.open_folder(it.id));
  refresh();
}

// ---------------------------------------------------------------- плеер
// звук отдаёт player.py по http (Range – перемотка); не заиграл формат – просим перекодированный
const audioEl = $("audio");
let pl = {id: null, converted: false, seeking: false};
const RATES = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
const rateText = r => String(+r.toFixed(2)).replace(".", ",") + "×";
function setRate(r, save = true) {
  r = Math.max(0.5, Math.min(2, Math.round(+r * 20) / 20)) || 1;
  audioEl.playbackRate = audioEl.defaultPlaybackRate = r;
  $("plRateBtn").textContent = $("plRateVal").textContent = rateText(r);
  $("plRateSlider").value = r;
  $("plRates").querySelectorAll("button").forEach(b => b.classList.toggle("on", +b.dataset.r === r));
  if (save) localStorage.setItem("sayso-rate", String(r));
}
$("plRates").innerHTML = RATES.map(r => `<button data-r="${r}">${rateText(r)}</button>`).join("");
$("plRates").onclick = e => { const b = e.target.closest("[data-r]"); if (b) setRate(b.dataset.r); };
$("plRateSlider").addEventListener("input", () => setRate($("plRateSlider").value));
setRate(localStorage.getItem("sayso-rate") || 1, false);

// громкость: значок по уровню, щелчок по значку – без звука и обратно
const VOL_ICON = {
  0: '<path d="M5 9v6h4l5 4V5L9 9H5z"/><path d="M17 9l5 6M22 9l-5 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
  1: '<path d="M5 9v6h4l5 4V5L9 9H5z"/><path d="M16.5 9.5a3.5 3.5 0 010 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
  2: '<path d="M5 9v6h4l5 4V5L9 9H5z"/><path d="M16.5 9.5a3.5 3.5 0 010 5M19 7a7 7 0 010 10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
};
let volBefore = 1;   // уровень до «без звука»
function setVol(v, save = true) {
  v = Math.max(0, Math.min(1, +v));
  audioEl.volume = v; audioEl.muted = v === 0;
  $("plVolSlider").value = v;
  $("plVol").innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor">${VOL_ICON[v === 0 ? 0 : v < 0.5 ? 1 : 2]}</svg>`;
  $("plVol").title = v === 0 ? "Включить звук" : "Без звука";
  if (save) localStorage.setItem("sayso-vol", String(v));
}
$("plVolSlider").addEventListener("input", () => { setVol($("plVolSlider").value); if (+$("plVolSlider").value > 0) volBefore = +$("plVolSlider").value; });
$("plVol").onclick = () => {
  if (audioEl.volume > 0) { volBefore = audioEl.volume; setVol(0); } else setVol(volBefore || 1);
};
{ const v = localStorage.getItem("sayso-vol"); setVol(v === null ? 1 : v, false); if (+v > 0) volBefore = +v; }

async function playItem(it) {
  if (pl.id === it.id) return togglePlay();
  await loadSource(it, false);
}
async function loadSource(it, convert, start = 0, stopAt = null) {
  pl = {id: it.id, converted: convert, seeking: false, start, stopAt};
  $("player").hidden = false; $("player").classList.add("loading");
  $("plName").textContent = $("plName").title = it.name;
  $("plCur").textContent = $("plDur").textContent = "0:00"; $("plSeek").value = 0;
  if (convert) $("plName").textContent = "Готовлю звук…";
  audioEl.removeAttribute("src"); audioEl.load();
  const r = await api.play_source(it.id, convert);
  if (pl.id !== it.id) return;   // пока готовился, выбрали другую запись
  $("plName").textContent = it.name;
  if (r.error) { toast(r.error); return closePlayer(); }
  audioEl.src = r.url;
  if (start) audioEl.currentTime = start;   // правки: с начала реплики
  audioEl.playbackRate = audioEl.defaultPlaybackRate;
  audioEl.play().catch(() => {});   // ошибка формата придёт событием error
  playButtons();
}
function togglePlay() { if (!pl.id) return; pl.stopAt = null; audioEl.paused ? audioEl.play().catch(() => {}) : audioEl.pause(); }
async function playRange(id, a, b) {   // правки: реплика записи с a по b секунд
  const it = snap && snap.items.find(x => x.id === id);
  if (!it) return toast("Записи больше нет в очереди");
  if (pl.id === id && audioEl.getAttribute("src") && !$("player").classList.contains("loading")) {
    pl.stopAt = b; audioEl.currentTime = a; audioEl.play().catch(() => {}); return;
  }
  await loadSource(it, false, a, b);
}
function closePlayer() {
  pl = {id: null, converted: false, seeking: false};
  audioEl.pause(); audioEl.removeAttribute("src"); audioEl.load();
  $("player").hidden = true; playButtons();
}
function seekBy(sec) { if (pl.id && isFinite(audioEl.duration)) audioEl.currentTime = Math.max(0, Math.min(audioEl.duration, audioEl.currentTime + sec)); }
function playButtons() {
  const on = pl.id && !audioEl.paused;
  $("plToggle").textContent = on ? "⏸" : "▶";
  document.querySelectorAll(".item [data-play]").forEach(b => {
    const mine = b.closest(".item").dataset.id === pl.id;
    b.classList.toggle("on", !!mine); b.textContent = mine && on ? "⏸" : "▶";
  });
}
function syncPlayer() {   // запись убрали или файла не стало – плеер закрывается; переименовали – новое имя
  if (!pl.id) return playButtons();
  const it = snap.items.find(x => x.id === pl.id);
  if (!it || it.state === "missing") return closePlayer();
  if ($("plName").textContent !== "Готовлю звук…") $("plName").textContent = $("plName").title = it.name;
  playButtons();
}
audioEl.addEventListener("loadedmetadata", () => {
  $("player").classList.remove("loading");
  $("plSeek").max = audioEl.duration || 0; $("plDur").textContent = ms(audioEl.duration);
});
audioEl.addEventListener("timeupdate", () => {
  if (pl.stopAt != null && audioEl.currentTime >= pl.stopAt) { pl.stopAt = null; audioEl.pause(); }
  for (const x of rvs.values()) if (x.rec === pl.id && x.onTime) x.onTime(audioEl.currentTime);   // правки этой записи открыты – подсветить реплику
  if (pl.seeking) return;
  $("plSeek").value = audioEl.currentTime; $("plCur").textContent = ms(audioEl.currentTime);
});
for (const ev of ["play", "pause", "ended"]) audioEl.addEventListener(ev, playButtons);
audioEl.addEventListener("error", () => {
  if (!pl.id || !audioEl.getAttribute("src")) return;
  const it = snap.items.find(x => x.id === pl.id);
  if (it && !pl.converted) loadSource(it, true, pl.start, pl.stopAt);   // кодек внутри файла окну незнаком – через ffmpeg
  else { toast("Запись не воспроизводится"); closePlayer(); }
});
$("plSeek").addEventListener("input", () => { pl.seeking = true; $("plCur").textContent = ms(+$("plSeek").value); });
$("plSeek").addEventListener("change", () => { audioEl.currentTime = +$("plSeek").value; pl.seeking = false; });
$("plToggle").onclick = togglePlay;
$("plBack").onclick = () => seekBy(-10);
$("plFwd").onclick = () => seekBy(10);
$("plClose").onclick = closePlayer;
document.addEventListener("keydown", e => {   // пробел – пауза, если не печатают в поле
  if (e.code !== "Space" || !pl.id || e.repeat || !($("t-queue").classList.contains("on") || $("t-review").classList.contains("on"))) return;
  const t = e.target, tag = t.tagName;
  if (t.closest && t.closest(".rv-find")) return;   // окно «Найти и заменить»: пробел – его галочкам и кнопкам
  if (t.isContentEditable || tag === "TEXTAREA" || tag === "SELECT" || (tag === "INPUT" && t.type !== "range" && t.type !== "checkbox")) return;
  e.preventDefault();   // и не нажимать кнопку в фокусе
  togglePlay();
});

// ---------------------------------------------------------------- переименование
function nameHtml(it) {
  const [stem, ext] = split(it.name);
  if (editing === it.id) return `<div class="name"><input id="renIn" value="${esc(stem)}" spellcheck="false"><span class="ext">${esc(ext)}</span></div>`;
  const err = renameErr[it.id] || (it.rename_error ? {msg: it.rename_error, busy: !!it.pending_name, name: it.pending_name} : null);
  const play = it.state === "missing" ? "" : `<button class="play" data-play title="Слушать">▶</button>`;
  return `<div class="name">${play}<span class="t" title="${esc(it.path)}\nДвойной щелчок – переименовать">${esc(it.name)}</span>
      ${it.state === "missing" ? "" : `<button class="ren" title="Переименовать">✎</button>`}</div>` +
    (it.pending_name && !it.rename_error ? `<div class="pending">Станет «${esc(it.pending_name)}», когда распознавание закончится или остановится</div>` : "") +
    (err ? `<div class="rerr">${esc(err.msg)}
      ${err.busy ? `<button data-ren="retry">Повторить</button>` : ""}<button data-ren="cancel">Оставить как было</button></div>` : "");
}

function renameHandlers(el, it) {
  const start = () => { editing = it.id; delete renameErr[it.id]; render(); const i = $("renIn"); if (i) { i.focus(); i.select(); } };
  const t = el.querySelector(".name .t"), b = el.querySelector(".name .ren");
  if (t && it.state !== "missing") t.ondblclick = start;
  if (b) b.onclick = start;
  const inp = el.querySelector("#renIn");
  if (inp) {
    let done = false;
    const finish = ok => { if (done) return; done = true; editing = null; if (ok && inp.value.trim() !== split(it.name)[0]) doRename(it, inp.value.trim()); else render(); };
    inp.onkeydown = e => { if (e.key === "Enter") finish(true); else if (e.key === "Escape") finish(false); };
    inp.onblur = () => finish(true);
  }
  el.querySelectorAll("[data-ren]").forEach(x => x.onclick = async () => {
    const e = renameErr[it.id] || {name: it.pending_name};
    delete renameErr[it.id];
    if (x.dataset.ren === "retry") doRename(it, e.name);
    else { await api.cancel_rename(it.id); refresh(); }
  });
}

async function doRename(it, name) {
  const r = await api.rename(it.id, name);
  if (r.error) renameErr[it.id] = {msg: r.error, busy: r.busy, name};
  else if (r.pending) toast("Переименуется, когда распознавание закончится или остановится");
  refresh();
}

// ---------------------------------------------------------------- перетаскивание: порядок
function dragHandlers(el, it) {
  const grip = el.querySelector(".grip");
  grip.ondragstart = e => { if (it.state === "running") return e.preventDefault(); dragId = it.id; el.classList.add("dragging"); e.dataTransfer.setData("text/plain", it.id); e.dataTransfer.setDragImage(el, 20, 20); };
  grip.ondragend = () => { dragId = null; render(); };
  el.addEventListener("dragover", e => {
    if (dragPerson || !dragId || dragId === it.id) return;
    e.preventDefault();
    const top = e.clientY - el.getBoundingClientRect().top < el.offsetHeight / 2;
    el.classList.toggle("over-top", top); el.classList.toggle("over-bottom", !top);
  });
  el.addEventListener("dragleave", () => el.classList.remove("over-top", "over-bottom"));
  el.addEventListener("drop", async e => {
    if (!dragId || dragPerson) return;
    e.preventDefault(); e.stopPropagation();
    const top = e.clientY - el.getBoundingClientRect().top < el.offsetHeight / 2;
    const ids = snap.items.map(x => x.id).filter(x => x !== dragId);
    const index = ids.indexOf(it.id) + (top ? 0 : 1);
    const moving = dragId;
    dragId = null;
    await api.move(moving, index);
    refresh();
  });
}

// ---------------------------------------------------------------- перетаскивание: файлы из Проводника (пути приходят в Python)
const qlist = $("qlist");
qlist.addEventListener("dragover", e => { if (dragId || dragPerson) return; e.preventDefault(); qlist.classList.add("over"); });
qlist.addEventListener("dragleave", e => { if (!qlist.contains(e.relatedTarget)) qlist.classList.remove("over"); });
qlist.addEventListener("drop", e => { if (dragId || dragPerson) return; e.preventDefault(); qlist.classList.remove("over"); });
$("pick").onclick = async () => { await api.pick_files(); refresh(); };   // что добавилось – событием queue
$("clearDone").onclick = async () => { await api.clear_done(); refresh(); };

// ---------------------------------------------------------------- люди: из стопки справа на запись
// почему человека нельзя положить на запись ("" – можно); причина видна на записи, пока его держат над ней
function denyPerson(it, name) {
  if (it.people_block) return it.people_block;
  if (it.people.includes(name)) return `${name} уже в этой записи`;
  if (it.clusters > 0 && it.people.length >= it.clusters) return `Участников ${it.clusters} – сначала увеличьте число`;
  return "";
}
function personDrop(el, it) {
  el.addEventListener("dragover", e => {
    if (!dragPerson) return;
    e.preventDefault();
    const bad = denyPerson(it, dragPerson);
    e.dataTransfer.dropEffect = bad ? "none" : "copy";
    el.classList.toggle("pdrop", !bad); el.classList.toggle("pdeny", !!bad);
    if (bad) el.dataset.deny = bad; else delete el.dataset.deny;
  });
  el.addEventListener("dragleave", e => { if (!el.contains(e.relatedTarget)) { el.classList.remove("pdrop", "pdeny"); delete el.dataset.deny; } });
  el.addEventListener("drop", async e => {
    if (!dragPerson) return;
    e.preventDefault(); e.stopPropagation();
    const name = dragPerson;
    dragPerson = null;
    toast(it.people_block || await api.add_person(it.id, name));
    refresh();
  });
}
function renderPool() {
  $("pool").innerHTML = voices.length
    ? voices.map(v => `<span class="chip${v.me ? " me" : ""}" draggable="true" data-p="${esc(v.name)}" title="Образцов голоса: ${v.n}">${v.me ? "Я · " : ""}${esc(v.name)}</span>`).join("")
    : "";
  $("pool").querySelectorAll(".chip").forEach(c => {
    c.ondragstart = e => { dragPerson = c.dataset.p; c.classList.add("dragging"); e.dataTransfer.setData("text/plain", c.dataset.p); e.dataTransfer.effectAllowed = "copy"; };
    c.ondragend = () => { dragPerson = null; c.classList.remove("dragging"); document.querySelectorAll(".pdrop,.pdeny").forEach(x => { x.classList.remove("pdrop", "pdeny"); delete x.dataset.deny; }); };
  });
}

// ---------------------------------------------------------------- кнопки внизу
function firstTodo() { return snap.items.find(x => TODO.has(x.state)); }
$("start").onclick = async () => { fatalText = ""; toast(await api.start()); refresh(); };
// «Пауза» – своя пользователя: и пока очередь держит текст на ходу, её можно поставить (останется после него)
$("pause").onclick = async () => { snap.user_paused ? toast(await api.resume()) : await api.pause(); refresh(); };
$("after").onclick = async () => { await api.stop_after(!snap.stop_after); refresh(); };
$("stop").onclick = async () => { await api.resume(); await api.stop_now(); refresh(); };

function renderControls() {
  const busy = snap.busy, todo = firstTodo();
  $("start").disabled = busy || !todo;
  $("start").textContent = todo && todo.state === "paused" ? "▶ Продолжить очередь" : "▶ Начать";
  $("pause").disabled = $("after").disabled = $("stop").disabled = !busy || snap.stopping;
  $("stop").textContent = snap.stopping ? "Останавливаю…" : "■ Стоп";
  $("pause").textContent = snap.user_paused ? "▶ Продолжить" : "⏸ Пауза";
  $("after").classList.toggle("after-on", !!snap.stop_after);
  renderNow();
}
function renderNow() {
  const now = $("now"), it = snap && snap.items.find(x => x.id === snap.running);
  const bad = !!fatalText && !(snap && snap.busy);
  now.classList.toggle("bad", bad); now.title = bad ? fatalText : "";
  // этап здесь не повторяется: он на самой записи, а скачивание и загрузка модели – справа вверху
  if (bad) now.textContent = fatalText;
  else if (it) now.innerHTML = `<b>${esc(it.name)}</b>` + (snap.stopping ? " – закончу начатый кусок и сохраню место"
      : (snap.paused ? " – на паузе" : "") + (snap.stop_after ? " · очередь остановится после неё" : ""));
  else now.textContent = snap && snap.busy ? (snap.stopping ? "Останавливаю…" : "Загружаю модель в память…") : "";
}
function renderStatus() {
  $("status").textContent = statusText; $("status").title = statusText; renderNow();
  if (downloading) renderModels();
}
function renderEstimate() {   // итог внизу – только когда есть что распознавать
  const todo = snap.items.filter(x => TODO.has(x.state));
  const prior = todo.some(x => x.eta_basis === "prior");
  $("total").innerHTML = todo.length
    ? `${snap.running ? "Дальше" : "Итого"} ${todo.length} ${plural(todo.length, "запись", "записи", "записей")}, <b>~${ms(snap.eta_total)}</b>`
    : "";
  $("total").title = !todo.length ? "" : prior ? "Примерно: на этой машине такой модели ещё не было" : "По прошлым прогонам на этой машине";
}

// ---------------------------------------------------------------- общие настройки
function curModel() { return info.models.find(m => m.key === snap.model_key) || info.models[0]; }
// чего не хватает для запуска (catalog.missing): подсказка у своего поля со ссылкой в настройки
function need(field) { return (snap.missing || []).find(x => x.field === field && x.key !== downloading); }
function needHtml(x) { return `Нужно скачать ${esc(x.what)} <button class="link" data-go="row-${x.key}">Перейти в настройки</button>`; }
function setNote(el, html, warn) {   // innerHTML – только если изменился: перестройка сбивает нажатие на ссылку
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
  el.classList.toggle("warn", warn);
}
function renderOptions() {
  if (!snap) return;
  const o = snap.options, busy = snap.busy;
  $("roles").checked = o.speakers;
  $("roles").disabled = busy;
  if (info) { $("threads").value = String(o.threads); threadsNote(); }
  $("threshold").value = o.threshold; $("voiceSim").value = o.voice_sim;
  const roles = need("speakers");
  setNote($("optsNote"), busy ? "Меняются, когда очередь стоит" : roles ? needHtml(roles) : "", !busy && !!roles);
  if (!info) { $("model").disabled = $("device").disabled = $("lang").disabled = true; $("modelNote").innerHTML = `<span class="loading">Проверяю устройства…</span>`; $("modelNote")._html = null; return; }
  const m = curModel();
  choice("model", info.models.map(x => [x.key, x.title]), m.key, busy);
  const nm = need("model");
  setNote($("modelNote"), nm ? needHtml(nm) : "", !!nm);
  const threads = o.threads || info.cpu_threads;   // «Потоков процессора» в настройках; 0 – авто
  // недоступных в списке нет; выбранное раньше и пропавшее (вынули видеокарту) остаётся, чтобы было видно, что выбрано
  choice("device", m.devices.filter(d => d.ok || d.setup || d.key === o.device).map(d => [d.key, d.title
    + (d.key === "cpu" ? ` – ${threads} ${plural(threads, "поток", "потока", "потоков")}` : d.ok || d.setup ? "" : " – недоступна")]), o.device, busy);
  const dev = m.devices.find(d => d.key === o.device), nd = need("device");   // видеокарта Intel без OpenVINO, NVIDIA без cuBLAS
  setNote($("deviceNote"), nd ? needHtml(nd) : esc(dev && dev.note ? dev.note : ""), !!(nd || (dev && dev.note)));
  const langs = langOrder(m.languages || Object.keys(LANG_NAMES));
  choice("lang", langs.map(c => [c, LANG_NAMES[c] || c]), langs.includes(o.lang) ? o.lang : langs[0], busy);   // GigaAM v4: только «Автоматически»
  $("langHint").dataset.tip = langs.length < 2 ? "tip-lang-auto" : "tip-lang";
  $("langHint").setAttribute("aria-describedby", $("langHint").dataset.tip);
}
async function goSettings(rowId) {   // в настройки, к строке модели, которую надо скачать
  document.querySelector("nav button[data-tab=t-settings]").click();
  await loadModels();   // строки моделей приходят не сразу
  const r = $(rowId); if (r) r.scrollIntoView({block: "center"});
}
// один вариант: поле остаётся на месте и того же вида, но без стрелки и не нажимается – выбирать не из чего
function choice(id, opts, value, disabled) {   // opts: [[значение, название]]
  const sel = $(id), one = opts.length < 2;
  fill(sel, opts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join(""));
  sel.value = value; sel.disabled = disabled;
  sel.classList.toggle("single", one); sel.tabIndex = one ? -1 : 0;
}
// варианты списка – только если они другие: перестройка сбивает набор названия с клавиатуры и фокус
function fill(sel, html) { if (sel._html !== html) { sel.innerHTML = html; sel._html = html; } }
// «Автоматически», русский, английский, дальше по алфавиту: в закрытом списке можно печатать название
function langOrder(codes) {
  const top = ["auto", "ru", "en"].filter(c => codes.includes(c));
  const name = c => LANG_NAMES[c] || c;
  return [...top, ...codes.filter(c => !top.includes(c)).sort((a, b) => name(a).localeCompare(name(b), "ru"))];
}
async function setOptions(changes) { toast(await api.set_options(changes)); refresh(); }
function renderThreads() {   // авто – сколько выбрал бы сам процессор; дальше – до всех потоков машины
  const n = [4, 6, 8, 12, 16, 24, 32].filter(v => v <= Math.max(info.cpu_total, info.cpu_threads));
  for (const v of [info.cpu_threads, snap ? snap.options.threads : 0]) if (v && !n.includes(v)) n.push(v);
  $("threads").innerHTML = `<option value="0">Авто – ${info.cpu_threads}</option>` +
    n.sort((a, b) => a - b).map(v => `<option value="${v}">${v}</option>`).join("");
  if (snap) $("threads").value = String(snap.options.threads);
  threadsNote(); threadsTip();
}
function threadsTip() {   // подсказка – под свой процессор: с энергоэффективными ядрами или без
  const h = document.querySelector('[data-tip^="tip-threads"]');
  h.dataset.tip = info.cpu_hybrid ? "tip-threads" : "tip-threads-plain";
  h.setAttribute("aria-describedby", h.dataset.tip);
}
function threadsNote() {
  const more = info && info.cpu_hybrid && +$("threads").value > info.cpu_threads;   // auto = потоки производительных ядер
  $("threadsNote").textContent = more ? "При задействовании энергоэффективных ядер распознавание может значительно замедлиться" : "";
}
function renderDefaultModel(key) {
  if (!info) return;
  key = key || defaultKey;
  fill($("defModel"), info.models.map(x => `<option value="${x.key}">${esc(x.title)}</option>`).join(""));
  if (key) $("defModel").value = key;
  renderDefNote();
}
function renderDefNote() {   // модель по умолчанию не скачана – сказать и дать скачать
  const r = modelRows.find(x => x.key === $("defModel").value);
  const need = r && !r.downloaded && r.key !== downloading;
  $("defNote").innerHTML = need ? `<span class="warn-text small">Модель необходимо скачать</span> <button class="small" data-get="${r.key}" ${downloading ? "disabled" : ""}>Скачать</button>` : "";
  $("defNote").querySelectorAll("[data-get]").forEach(b => b.onclick = () => getModel(b.dataset.get));
}
// устройство и язык под модель подбирает catalog.fit_options – то же правило, что у модели по умолчанию
$("model").onchange = async () => { toast(await api.choose_model($("model").value)); refresh(); };
document.querySelector(".side").addEventListener("click", e => {   // «Перейти в настройки» у подсказок
  const b = e.target.closest("[data-go]"); if (b) goSettings(b.dataset.go);
});
$("device").onchange = () => setOptions({device: $("device").value});
$("lang").onchange = () => setOptions({lang: $("lang").value});
$("roles").onchange = () => setOptions({speakers: $("roles").checked});
$("threads").onchange = () => { threadsNote(); setOptions({threads: +$("threads").value}); };
$("threshold").onchange = () => { const v = +$("threshold").value; if (v >= 0.5 && v <= 0.99) setOptions({threshold: v}); else refresh(); };
$("voiceSim").onchange = () => { const v = +$("voiceSim").value; if (v >= 0.3 && v <= 0.95) setOptions({voice_sim: v}); else refresh(); };

// ---------------------------------------------------------------- диктофон
let rec = {recording: false, on: {mic: true, sys: true}, levels: {}, missing: {}, available: {}}, recTimer = null, recBusy = false;
let recJob = "";   // id сохранённой записи в очереди: её распознавание видно и здесь
let recFinal = "";   // id записи, чей готовый текст показан вместо текста на ходу
async function showRecFinal(id) {   // распознана или поправлена: в диктофоне – готовый текст с именами
  recFinal = id;
  const r = await api.result_lines(id);
  if (recJob !== id || !r.lines || !r.lines.length) return;
  const order = [];
  dropDrafts(); $("liveFinals").innerHTML = "";
  for (const l of r.lines) {
    const d = lineEl({src: "fin", start: l.start, who: l.who, text: l.text, voice: null}, false);
    if (l.who) { if (!order.includes(l.who)) order.push(l.who); d.classList.add("v" + order.indexOf(l.who) % 8); }
    $("liveFinals").appendChild(d);
  }
  renderLiveMode();
}
$("recSpeakers").checked = localStorage.getItem("sayso-rec-speakers") !== "0";
$("recSpeakers").onchange = () => { localStorage.setItem("sayso-rec-speakers", $("recSpeakers").checked ? "1" : "0"); renderRecNote(); };
// «Спикеры» после записи считает очередь: моделей разметки нет – сказать до записи, а не после «Стоп».
// Самому тексту на ходу они не обязательны: без них он подписан по источнику, а не по голосам
function renderRecNote() {
  const r = modelRows.find(x => x.key === "roles"), no = !!r && !r.downloaded && r.key !== downloading && $("recSpeakers").checked;
  setNote($("recNote"), no ? needHtml({key: "roles", what: "модели разметки голоса"}) : "", no);
}
$("recNote").addEventListener("click", e => { const b = e.target.closest("[data-go]"); if (b) goSettings(b.dataset.go); });
function renderRecJob() {
  const el = $("recJob"), it = recJob && snap ? snap.items.find(x => x.id === recJob) : null;
  let html = "";
  if (it && it.state === "running") {
    const l = live[it.id], name = l && l.stages[l.index];
    html = name ? `${esc(name)}… ${Math.round(Math.min(l.frac, 1) * 100)}%` : "Распознаётся…";
  } else if (it && it.state === "done") {
    const lost = it.lost || [];
    html = `<span class="badge b-done">Готово</span>`
      + (lost.length ? `<span class="pchip lost" title="Отмечены, но в записи их голос не нашёлся">Не найдены: ${esc(lost.join(", "))}</span>` : "")
      + pageBtn(it, "data-rj")
      + `<button class="small" data-rj="text">Текст</button><button class="small" data-rj="folder">Папка</button>`;
    if (recFinal !== it.id) showRecFinal(it.id);
  } else if (it && it.state === "error") {
    html = `<span class="badge b-error">Ошибка</span> ${esc(it.error)} <button class="small" data-rj="retry">Повторить</button>`;
  } else if (it && awaitsModel(it)) html = recognizedChips(it) + pageBtn(it, "data-rj");   // потом выбрали другую модель
  else if (it && it.state === "paused") html = "Остановлено";
  else if (it && it.state === "queued") html = snap.paused ? "В очереди, очередь на паузе" : "В очереди";
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
}
$("recJob").onclick = async e => {
  const b = e.target.closest("[data-rj]"), it = b && snap.items.find(x => x.id === recJob);
  if (!it) return;
  if (b.dataset.rj === "retry") { await api.retry(it.id); if (!snap.busy) toast(await api.start()); refresh(); }
  else act(it, b.dataset.rj, b);
};
const meterWidth = peak => peak > 0 ? Math.max(0, Math.min(1, (20 * Math.log10(peak) + 60) / 60)) * 100 : 0;   // -60..0 дБ
function renderRec() {
  const can = s => !rec.available[s] && !rec.missing[s];
  document.querySelectorAll("[data-src]").forEach(b => {
    const s = b.dataset.src;
    b.classList.toggle("on", rec.on[s] && can(s));
    b.disabled = !can(s);
    b.title = can(s) ? "Включить или выключить, можно и во время записи" : rec.available[s] || rec.missing[s];
    $("m-" + s).style.width = rec.recording && rec.on[s] ? meterWidth(rec.levels[s] || 0) + "%" : 0;
  });
  const none = !["mic", "sys"].some(s => rec.on[s] && can(s));
  $("srcNote").textContent = none ? (rec.recording ? "Оба источника выключены – пишется тишина" : "Включите хотя бы один источник") : "";
  $("clock").textContent = hms(rec.recording ? rec.sec : 0);
  const b = $("recBtn");
  b.classList.toggle("on", rec.recording);
  b.textContent = recBusy ? (rec.recording ? "Сохранение" : "…") : rec.recording ? "Стоп" : "Запись";
  b.classList.toggle("long", b.textContent.length > 6);
  b.disabled = recBusy || (none && !rec.recording);
}
async function loadRec() {
  rec = await api.rec_info(); renderRec();
  if (!rec.recording) loadPP();
  if (localStorage.getItem("sayso-live") === "1" && !rec.live) setLive(true, true);   // модель – заранее
  else { $("liveOn").checked = !!rec.live; renderLiveMode(); }
}
async function pollRec() {
  const a = rec.available, was = rec.missing || {};
  rec = {...await api.rec_state(), available: a};
  for (const s in rec.missing) if (!was[s]) toast((s === "sys" ? "Звук компьютера" : "Микрофон") + " отключился: " + rec.missing[s]);
  renderRec();
}
document.querySelectorAll("[data-src]").forEach(b => b.onclick = async () => {
  const a = rec.available; rec = {...await api.rec_source(b.dataset.src, !rec.on[b.dataset.src]), available: a}; renderRec();
});
$("recBtn").onclick = async () => {
  recBusy = true; renderRec();
  try {
    if (!rec.recording) {
      const r = await api.rec_start();   // с текстом на ходу ждёт загрузки модели
      if (r.error) return toast(r.error);
      rec = {...r, available: rec.available};
      $("saved").innerHTML = ""; recJob = ""; renderRecJob(); clearLive(); loadPP();
      if (r.live_error) liveOff(r.live_error + ". Запись идёт без текста на ходу");
      const lost = Object.values(rec.missing);
      if (lost.length) toast("Пишется без: " + lost.join("; "));
      recTimer = setInterval(pollRec, 100);
    } else {
      clearInterval(recTimer); recTimer = null;
      const r = await api.rec_stop($("recSpeakers").checked);
      if (r.error) toast(r.error);
      else {
        $("saved").innerHTML = `Сохранено в <span class="path" title="${esc(r.path)}">${esc(r.path)}</span> <button class="link" id="openSaved">Показать в папке</button>`;
        $("openSaved").onclick = async () => toast(await api.reveal(r.path));
        dropDrafts();
        recJob = r.id;
        toast(r.message);
        refresh();
        loadPP();   // следующая запись – со своими участниками
      }
      await loadRec();
    }
  } catch (e) { toast(String(e.message || e)); }
  finally { recBusy = false; renderRec(); }
};

// ---------------------------------------------------------------- текст на ходу
// закреплённые фразы – по времени в #liveFinals, черновики (серым, по одному на источник) – под ними
let liveBusy = false;
let liveHidden = false;   // «Текст на ходу» выключили сами: вид без текста, пока не включат или не начнут новую запись
async function setLive(on, quiet = false) {
  liveBusy = true; $("liveOn").disabled = true;
  let r;
  try { r = await api.live_set(on); }
  catch (e) { r = {on: false, error: String(e.message || e)}; }
  finally { liveBusy = false; $("liveOn").disabled = false; }
  $("liveOn").checked = r.on;
  if (!on) liveHidden = true; else if (r.on) liveHidden = false;
  localStorage.setItem("sayso-live", r.on ? "1" : "0");
  setNote($("liveNote"), r.need ? `${esc(r.error)} <button class="link" data-go="${r.need}">Перейти в настройки</button>`
    : quiet ? "" : esc(r.error || ""), !!r.error && !quiet);
  if (!r.on && !r.need && quiet) localStorage.setItem("sayso-live", "0");
  renderLiveMode();
}
$("liveOn").onchange = () => setLive($("liveOn").checked);
$("liveNote").addEventListener("click", e => { const b = e.target.closest("[data-go]"); if (b) goSettings(b.dataset.go); });
function renderLiveMode() {
  $("recWrap").classList.toggle("live", $("liveOn").checked || ($("liveFinals").children.length > 0 && !liveHidden));
}
let voiceLabels = {};   // номер участника -> подпись (после переименования и объединения – новая)
function lineEl(e, draft) {
  const d = document.createElement("div");
  d.className = `ln ${e.src}${draft ? " draft" : ""}${e.who ? "" : " nw"}`;
  d.dataset.start = e.start;
  if (e.voice !== null && e.voice !== undefined) { d.dataset.voice = e.voice; d.classList.add("v" + (e.voice % 8)); }
  d.innerHTML = `<span class="tm">${hms(e.start)}</span><span class="who">${esc(e.who)}</span><span class="tx">${esc(e.text)}</span>`;
  return d;
}
function liveEvent(e) {
  if (e.kind === "error") { liveOff(e.text); return; }
  if (e.kind === "voices") { setVoices(e); return; }
  const box = $("liveText"), bottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  if (e.kind === "final") {
    const list = $("liveFinals"), el = lineEl(e, false);
    const after = [...list.children].find(x => +x.dataset.start > e.start);   // микрофон закрепляется чуть позже
    list.insertBefore(el, after || null);
  } else if (e.kind === "partial") {
    const old = $("liveDrafts").querySelector(`.${e.src}`);
    if (old) old.remove();
    if (e.text) $("liveDrafts").appendChild(lineEl(e, true));
  }
  renderLiveMode();
  if (bottom) box.scrollTop = box.scrollHeight;   // прокрутка – только если не листали вверх
}
function liveOff(why) {   // текст на ходу выключился сам: модель не загрузилась, сломался, не успевает
  $("liveOn").checked = false; localStorage.setItem("sayso-live", "0");
  setNote($("liveNote"), esc(why), true); dropDrafts(); renderLiveMode();
}
function clearLive() { liveHidden = false; $("liveFinals").innerHTML = ""; dropDrafts(); renderLiveMode(); }

// ---------------------------------------------------------------- участники записи (панель над текстом)
// появляются сами (по голосу: из «Людей» с именем, иначе «Спикер N»), их можно добавить заранее,
// переименовать (двойной щелчок), объединить (перетащить на другого), убрать, пока не говорили
let ppRows = [], ppOn = true, ppDrag = null;
async function loadPP() { applyPP(await api.live_people()); }
function applyPP(r) {
  if (!r) return;
  if (r.error) toast(r.error);
  ppRows = r.rows || []; ppOn = r.voices !== false;
  if (r.labels) setVoices(r);
  renderPP();
}
function renderPP() {
  const box = $("pp");
  box.hidden = !ppOn;
  if (box.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;   // правят имя
  $("ppPeople").innerHTML = (voices || []).map(p => `<option value="${esc(p.name)}">`).join("");
  box.innerHTML = ppRows.map(r => `<span class="chip v${r.id % 8}${r.named ? "" : " unnamed"}${r.fixed ? " fixed" : ""}" data-id="${r.id}"
      ${r.fixed ? "" : 'draggable="true"'} title="${r.fixed ? "Сказанное в микрофон" : "Двойной щелчок – переименовать, перетащить на другого – объединить"}">
      <i class="dot"></i><span class="nm">${r.me ? "Я · " : ""}${esc(r.label)}</span>${!r.fixed && !r.phrases ? '<button class="x" title="Убрать">✕</button>' : ""}</span>`).join("")
    + `<input class="add" id="ppAdd" list="ppPeople" placeholder="+ участник" maxlength="200" spellcheck="false">`;
}
$("pp").addEventListener("keydown", async e => {
  if (e.target.id === "ppAdd" && e.key === "Enter" && e.target.value.trim()) {
    const name = e.target.value; e.target.value = ""; e.target.blur(); applyPP(await api.live_add(name));
  }
});
$("pp").addEventListener("click", async e => {
  const x = e.target.closest(".x"), chip = e.target.closest(".chip");
  if (x && chip) applyPP(await api.live_remove(+chip.dataset.id));
});
$("pp").addEventListener("dblclick", e => {
  const chip = e.target.closest(".chip");
  if (!chip || chip.classList.contains("fixed")) return;
  const r = ppRows.find(r => r.id === +chip.dataset.id), nm = chip.querySelector(".nm");
  nm.innerHTML = `<input list="ppPeople" maxlength="200" spellcheck="false">`;
  const inp = nm.querySelector("input");
  inp.value = r && r.named ? r.label : ""; inp.focus(); inp.select();
  let done = false;
  const finish = async ok => {
    if (done) return; done = true;
    const v = inp.value.trim();
    inp.blur();
    if (ok && v && (!r || v !== r.label)) applyPP(await api.live_rename(+chip.dataset.id, v)); else renderPP();
  };
  inp.onkeydown = e => { if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); };
  inp.onblur = () => finish(true);
});
$("pp").addEventListener("dragstart", e => {
  const chip = e.target.closest(".chip");
  if (!chip || chip.classList.contains("fixed")) return;
  ppDrag = +chip.dataset.id; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", "");
});
$("pp").addEventListener("dragover", e => {
  const chip = e.target.closest(".chip");
  if (ppDrag === null || !chip || +chip.dataset.id === ppDrag) return;
  e.preventDefault();
  document.querySelectorAll("#pp .chip.over").forEach(c => c !== chip && c.classList.remove("over"));
  chip.classList.add("over");
});
$("pp").addEventListener("dragleave", e => { const chip = e.target.closest(".chip"); if (chip && !chip.contains(e.relatedTarget)) chip.classList.remove("over"); });
$("pp").addEventListener("drop", async e => {
  const chip = e.target.closest(".chip"), src = ppDrag;
  ppDrag = null;
  if (!chip || src === null || +chip.dataset.id === src) return;
  e.preventDefault();
  applyPP(await api.live_merge(src, +chip.dataset.id));
});
$("pp").addEventListener("dragend", () => { ppDrag = null; document.querySelectorAll("#pp .chip.over").forEach(c => c.classList.remove("over")); });
function setVoices(e) {
  if (e.rows && e.kind === "voices") { ppRows = e.rows; renderPP(); }
  voiceLabels = e.labels || {};
  document.querySelectorAll("#liveFinals .ln[data-voice]").forEach(d => {
    const w = d.querySelector(".who"), t = voiceLabels[d.dataset.voice];
    if (t !== undefined && w.textContent !== t) w.textContent = t;
  });
}
function dropDrafts() { $("liveDrafts").innerHTML = ""; }

// ---------------------------------------------------------------- настройки программы: модели
let modelRows = [], downloading = "";
async function loadModels() {
  const r = await api.models();
  if (r.error) return toast(r.error);
  modelRows = r.rows; downloading = r.downloading; renderModels();
}
const sizeText = mb => `${mb.toLocaleString("ru-RU")} МБ`;   // везде МБ: 1 530 МБ
function modelRow(r) {   // как таблица в Проводнике: состояние, размер отдельной колонкой справа, кнопки
  const [yes, part, no] = r.tool ? ["Скачан", "Скачан не весь", "Не скачан"] : ["Скачана", "Скачана не вся", "Не скачана"];
  const env = r.tool && r.downloaded && !r.present;   // OpenVINO стоит в окружении: размер не наш
  const state = r.key === downloading ? esc(statusText || "Скачивается…")
    : r.pending ? "Удалится при следующем запуске" : r.cache ? "" : r.downloaded ? yes : r.present ? part : no;
  const size = r.pending || env || r.key === downloading ? "" : sizeText(r.mb);
  const btn = r.key === downloading || r.pending ? "" :
    (r.downloaded ? "" : `<button class="small" data-get="${r.key}" ${downloading ? "disabled" : ""}>Скачать</button>`) +
    (r.present ? `<button class="small danger" data-del="${r.key}">Удалить</button>` : "");
  return `<div class="srow mrow" id="row-${r.key}"><div>${esc(r.title)}</div><div class="mute small">${state}${r.problem ? `<div class="warn-text">${esc(r.problem)}</div>` : ""}</div>` +
    `<div class="mute small size">${size}</div><div class="mbtn">${btn}</div></div>`;
}
async function getModel(key) {
  downloading = key; statusText = ""; renderModels(); renderOptions();   // до вызова: конец может прийти раньше ответа
  const msg = await api.download_model(key);
  if (msg) { toast(msg); loadModels(); }
}
function renderModels() {
  for (const g of ["asr", "roles"]) $("models-" + g).innerHTML = modelRows.filter(r => r.group === g).map(modelRow).join("");
  $("ovHelp").hidden = !modelRows.some(r => r.key === "openvino");
  $("cudaHelp").hidden = !modelRows.some(r => r.key === "cublas");
  renderRecNote();
  $("models-asr").querySelectorAll("[data-get]").forEach(b => b.onclick = () => getModel(b.dataset.get));
  $("models-roles").querySelectorAll("[data-get]").forEach(b => b.onclick = () => getModel(b.dataset.get));
  renderDefNote();
  $("t-settings").querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
    const r = modelRows.find(x => x.key === b.dataset.del);
    if (!await ask(`Удалить ${r.title}?`, "Удалить")) return;
    const s = await api.delete_model(r.key);
    if (s.error) toast(s.error); else { modelRows = s.rows; renderModels(); refresh(); if (s.message) toast(s.message); }
  });
}

// ---------------------------------------------------------------- настройки программы
async function loadSettings() {
  const s = await api.settings();
  if (s.error) return toast(s.error);
  $("mdir").textContent = $("mdir").title = s.models_dir;
  $("rdir").textContent = $("rdir").title = s.recordings_dir;
  defaultKey = s.default_model; renderDefaultModel(defaultKey);
}

$("defModel").onchange = async () => {
  const s = await api.set_default_model($("defModel").value);
  if (s.error) toast(s.error); else { defaultKey = s.default_model; toast(s.message); }
  renderDefaultModel(defaultKey); refresh();
};
$("chModels").onclick = async () => { const s = await api.choose_dir("models"); if (s.error) toast(s.error); loadSettings(); refresh(); };
$("chRec").onclick = async () => { const s = await api.choose_dir("recordings"); if (s.error) toast(s.error); loadSettings(); };
$("openModels").onclick = async () => toast(await api.open_dir("models"));
$("openRec").onclick = async () => toast(await api.open_dir("recordings"));
// ---------------------------------------------------------------- «Люди» в настройках
// имя меняется прямо в строке (✎ или двойной щелчок), как у записи в очереди: в «Людях» и в очереди
// сразу; если человек есть в готовых расшифровках – под строкой вопрос, менять ли и там
let ren = null;   // {old, name, step: "edit"|"ask"|"busy", files, err}
function nameCell(v) {
  const tag = v.me ? `<span class="me-tag">вы</span>` : "";
  if (ren && ren.old === v.name && ren.step === "edit")
    return `<div class="pname"><input id="pRenIn" value="${esc(ren.name || v.name)}" maxlength="200" spellcheck="false" autocomplete="off">${tag}</div>`;
  return `<div class="pname"><span class="t" title="Двойной щелчок – переименовать">${esc(v.name)}</span>${tag}<button class="ren" title="Переименовать">✎</button></div>`;
}
function renRow(v) {   // под строкой: ошибка или вопрос про готовые расшифровки
  if (!ren || ren.old !== v.name) return "";
  if (ren.step === "ask") return `<div class="rerr ask">«${esc(ren.old)}» есть в ${ren.files} ${plural(ren.files, "готовой расшифровке", "готовых расшифровках", "готовых расшифровках")}.
      <button data-rq="all">Поменять и там</button><button data-rq="people">Только в «Людях»</button><button data-rq="cancel">Отмена</button></div>`;
  return ren.err ? `<div class="rerr">${esc(ren.err)}</div>` : "";
}
function renderVoices() {
  if (ren && ren.step === "edit" && document.activeElement && document.activeElement.id === "pRenIn") return;   // правят имя
  const me = voices.find(v => v.me);
  const row = v => `<div class="srow" data-person="${esc(v.name)}">${nameCell(v)}<div class="mute small">образцов голоса: ${v.n}</div>
      <div>${v.me ? (v.n ? `<button class="small danger" data-v="${esc(v.name)}" data-me="1">Удалить голос</button>` : "")
        : `<button class="small danger" data-v="${esc(v.name)}">Удалить</button>`}</div>${renRow(v)}</div>`;
  $("voices").innerHTML = (me ? row(me) : `<div class="srow"><div>Вы</div><div></div><div><button class="small" id="meEdit">Указать имя</button></div></div>`)
    + voices.filter(v => !v.me).map(row).join("");
  if ($("meEdit")) $("meEdit").onclick = () => askMe(false, "");
  $("voices").querySelectorAll(".srow[data-person]").forEach(r => {
    const name = r.dataset.person, start = () => {
      if (ren && (ren.step === "busy" || ren.step === "ask")) return;   // идёт прежнее переименование
      ren = {old: name, name, step: "edit"}; renderVoices(); const i = $("pRenIn"); i.focus(); i.select();
    };
    const t = r.querySelector(".pname .t"), b = r.querySelector(".pname .ren");
    if (t) t.ondblclick = start;
    if (b) b.onclick = start;
    r.querySelectorAll("[data-rq]").forEach(x => x.onclick = () => {
      if (x.dataset.rq === "cancel") { ren = null; renderVoices(); }
      else if (ren && ren.step === "ask") renDo(x.dataset.rq === "all");
    });
  });
  const inp = $("pRenIn");
  if (inp) {
    let done = false;
    const finish = ok => { if (done) return; done = true; ok ? renNext(inp.value.trim()) : (ren = null, renderVoices()); };
    inp.oninput = () => { ren.name = inp.value; };   // перерисовка списка не теряет набранное
    inp.onkeydown = e => { if (e.key === "Enter") finish(true); else if (e.key === "Escape") finish(false); };
    inp.onblur = () => finish(true);
  }
  $("voices").querySelectorAll("[data-v]").forEach(b => b.onclick = async () => {
    const name = b.dataset.v;
    if (!await (b.dataset.me ? ask("Удалить образцы вашего голоса?", "Удалить", "Имя останется, голос запишется заново")
      : ask(`Удалить голос «${name}»?`, "Удалить", "Он уберётся и из записей в очереди"))) return;
    voices = await api.delete_voice(name);
    renderPool(); renderVoices(); refresh();
  });
}
async function renNext(name) {
  if (!ren) return;
  if (!name || name === ren.old) { ren = null; renderVoices(); return; }
  const mine = ren = {old: ren.old, name, step: "busy", err: ""};
  renderVoices();
  const u = await api.person_usage(mine.old);
  if (ren !== mine) return;   // пока ждали – отменили
  if (u.files) { ren = {...mine, step: "ask", files: u.files}; renderVoices(); } else renDo(false);
}
function renBack(err) {   // имя не подошло: снова в поле, причина под строкой
  ren = {old: ren.old, name: ren.name, step: "edit", err}; renderVoices();
  const i = $("pRenIn"); if (i) { i.focus(); i.select(); }
}
async function renDo(files, sure = false) {
  const {old, name} = ren;
  ren = {...ren, step: "busy"};   // второй щелчок по кнопке вопроса не шлёт переименование ещё раз
  renderVoices();
  const r = await api.rename_person(old, name, files, sure);
  if (r.confirm) {
    if (await ask(r.confirm, "Да, мой")) return renDo(files, true);
    return renBack("Выберите другое имя");
  }
  if (r.error && !r.people) return renBack(r.error);
  ren = null;
  voices = r.people; renderPool(); renderVoices(); refresh();
  toast(r.error || (r.changed ? `Имя поменялось в ${r.changed} ${plural(r.changed, "расшифровке", "расшифровках", "расшифровках")}` : ""));
}

// ---------------------------------------------------------------- «Я»: имя пользователя
let meFirst = false;
function askMe(first, name = "") {   // first – первый запуск: «Пропустить»; потом – смена имени, «Отмена»
  meFirst = first;
  $("meTitle").textContent = first ? "Как вас зовут?" : "Ваше имя";
  $("meSkip").textContent = first ? "Пропустить" : "Отмена";
  $("meName").value = name; $("meErr").textContent = "";
  $("meDlg").hidden = false; $("meName").focus(); $("meName").select();
}
async function saveMe(name, sure = false) {
  const r = await api.set_me(name, sure);
  if (r.confirm) { if (await ask(r.confirm, "Да, мой")) saveMe(name, true); else $("meErr").textContent = "Выберите другое имя"; return; }
  if (r.error) { $("meErr").textContent = r.error; return; }
  $("meDlg").hidden = true; voices = r.people; renderPool(); renderVoices(); refresh();
}
$("meOk").onclick = () => { const v = $("meName").value.trim(); if (v) saveMe(v); else $("meErr").textContent = "Введите имя"; };
$("meSkip").onclick = () => { if (meFirst) saveMe(""); else $("meDlg").hidden = true; };
$("meName").onkeydown = e => { if (e.key === "Enter") $("meOk").click(); else if (e.key === "Escape") $("meSkip").click(); };

// ---------------------------------------------------------------- справка «?»
// одна всплывающая подсказка поверх окна: боковая панель прокручивается и обрезала бы вложенную
const tipBox = document.createElement("div");
tipBox.className = "tip"; tipBox.hidden = true; tipBox.setAttribute("role", "tooltip"); document.body.appendChild(tipBox);
function showTip(h) {
  tipBox.innerHTML = $(h.dataset.tip).innerHTML; tipBox.hidden = false;
  const r = h.getBoundingClientRect(), w = tipBox.offsetWidth, ht = tipBox.offsetHeight;
  const left = Math.max(8, Math.min(r.left - 10, innerWidth - w - 8));
  const top = Math.max(8, r.bottom + 6 + ht > innerHeight - 8 ? r.top - 6 - ht : r.bottom + 6);
  tipBox.style.left = left + "px"; tipBox.style.top = top + "px";
}
$("tip-review").innerHTML = SaysoReview.HELP;   // шпаргалка правок – от общего редактора
document.querySelectorAll(".hint").forEach(h => {
  h.setAttribute("aria-describedby", h.dataset.tip);   // текст справки – и для экранного диктора
  h.onmouseenter = h.onfocus = () => showTip(h);
  h.onmouseleave = h.onblur = () => { tipBox.hidden = true; };
  h.onclick = () => showTip(h);
});

// ---------------------------------------------------------------- вкладки «Правки»
// по вкладке на расшифровку (запись и модель), как в браузере: «Правки» у уже открытой – переход к ней; редактор – ui/review.js,
// черновик – файлом у результата (Python), звук – общим плеером
const rvs = new Map();   // ключ вкладки (запись и модель) -> {id – этот ключ, rec – id записи, ed, el, tab, title, status, onTime, savedEdits, draftTimer, draftBody}
let rv = null;   // показанная сейчас
let rvDraftChain = Promise.resolve();
function draftOp(id, body) {   // запись и удаление черновика – строго по очереди: удалённый не вернётся
  const op = rvDraftChain.then(() => api.review_draft(id, body)).then(err => { if (err) toast(err); return !err; }, () => false);
  rvDraftChain = op;
  return op;   // -> записалось ли
}
const rvDirty = r => !!r.ed && r.ed.edits > 0 && r.ed.edits !== r.savedEdits;
async function openReview(it, tag) {
  const open = [...rvs.values()].find(x => x.rec === it.id && x.tag === tag);
  if (open) return showReview(open.id);
  const r = await api.review_open(it.id, tag);
  if (r.error) return toast(r.error);
  if (rvs.has(r.id)) return showReview(r.id);   // пока открывалась, щёлкнули ещё раз
  const x = {id: r.id, rec: it.id, tag, ed: null, el: document.createElement("div"), tab: document.createElement("button"),
    title: `${r.title} · ${modelTitle(tag)}`, status: "", onTime: null, savedEdits: -1, draftTimer: null, draftBody: undefined};
  x.el.className = "rv-ed";
  $("rvEditors").appendChild(x.el);
  x.tab.className = "rv-tab"; x.tab.dataset.tab = "t-review"; x.tab.dataset.rv = x.id; x.tab.title = x.title;
  x.tab.innerHTML = `<span class="nm">${esc((it.reviews || []).length > 1 ? x.title : r.title)}</span><span class="rv-x" title="Закрыть правки">✕</span>`;
  x.tab.onclick = e => e.target.classList.contains("rv-x") ? closeReview(x.id) : showReview(x.id);
  $("rvTabs").appendChild(x.tab);
  rvs.set(x.id, x);
  mountReview(x, r);
  showReview(x.id);
}
function mountReview(x, r) {
  x.onTime = null;
  if (x.ed) x.ed.destroy();   // правки применены – прежний редактор со своими клавишами не нужен
  x.ed = SaysoReview.create(x.el, r.data, {
    draft: r.draft,
    saveDraft: d => draftSoon(x, d),
    play: (a, b) => playRange(x.rec, a, b),
    onTime: cb => { x.onTime = cb; },
    status: t => { x.applyMsg = false; rvStatus(x, t); },
  });
  x.tab.classList.toggle("dirty", rvDirty(x));
}
function rvStatus(x, t) {
  x.status = t;
  x.tab.classList.toggle("dirty", rvDirty(x));
  if (rv === x) $("rvStatus").textContent = $("rvStatus").title = t;
}
function showReview(id) {
  rv = rvs.get(id);
  for (const x of rvs.values()) x.el.hidden = x !== rv;
  $("rvTitle").textContent = $("rvTitle").title = rv.title;
  $("rvStatus").textContent = $("rvStatus").title = rv.status;
  showTab("t-review");
  rv.tab.scrollIntoView({inline: "nearest"});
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
    // только поверх счётчика правок: сообщение о применении (или его ошибке) не затирать
    if (ok && body && rvs.get(x.id) === x && x.ed.edits === n && !x.applyMsg)
      rvStatus(x, `правок: ${n} · черновик сохранён ${new Date().toLocaleTimeString("ru", {hour: "2-digit", minute: "2-digit"})}`);
  });
}
async function saveReview(x = rv) {
  if (!x || x.saving) return false;
  if (!rvDirty(x)) {   // применять нечего: второй раз те же голоса легли бы в профили ещё раз
    rvStatus(x, x.ed.edits ? "Эти правки уже применены" : "Правок нет");
    return true;
  }
  x.saving = true;
  const out = x.ed.payload(), n = x.ed.edits;
  let r;
  try {
    await flushDraft(x);
    r = await api.review_save(x.id, JSON.stringify(out, null, 1));
  } finally { x.saving = false; }
  x.applyMsg = true;   // сообщения о применении не затирать временем черновика
  if (!r.ok) { rvStatus(x, r.text); return false; }
  x.savedEdits = n;
  rvStatus(x, r.text);
  if (x.ed.edits !== n) x.ed.keepDraft();   // правили, пока сохранялось: черновик (прежний убран) – заново
  return true;
}
async function reviewEvent(e) {
  const x = rvs.get(e.id);
  if (e.askNamesakes) askNamesakes(e.askNamesakes, e.id);
  if (!x) {   // правки этой записи уже закрыты: итог – всплывающим сообщением
    if (!e.askNamesakes && e.done != null) toast(e.text);
    return;
  }
  if (e.failed) x.savedEdits = -1;   // не применились: правки снова не применены, черновик – вернуть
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
let rvCloseAnswer = null;
function closeReview(id) {   // -> true, если закрыли
  return new Promise(resolve => {
    const x = rvs.get(id);
    if (!x) return resolve(true);
    const done = async how => {
      $("rvCloseDlg").hidden = true; rvCloseAnswer = null;
      if (how === "cancel") return resolve(false);
      if (how === "save" && !await saveReview(x)) return resolve(false);
      await flushDraft(x);   // «оставить черновиком»: подхватится при следующем открытии
      if (rvs.get(id) !== x) return resolve(true);
      api.review_close(id);
      rvs.delete(id); x.ed.destroy(); x.el.remove(); x.tab.remove();
      if (rv === x) {   // закрыли показанную: соседняя вкладка правок, иначе очередь
        rv = null;
        const next = [...rvs.values()].pop();
        if ($("t-review").classList.contains("on")) next ? showReview(next.id) : showTab("t-queue");
      }
      resolve(true);
    };
    if (!rvDirty(x)) return done("keep");
    if (rv !== x) showReview(id);   // спрашивают про эту – её и видно
    rvCloseAnswer = done;
    $("rvCloseDlg").hidden = false;
  });
}
$("rvCloseSave").onclick = () => rvCloseAnswer && rvCloseAnswer("save");
$("rvCloseKeep").onclick = () => rvCloseAnswer && rvCloseAnswer("keep");
$("rvCloseCancel").onclick = () => rvCloseAnswer && rvCloseAnswer("cancel");
$("rvSave").onclick = () => saveReview();
document.addEventListener("keydown", e => {   // Ctrl+S во вкладке правок – «Применить»
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.code !== "KeyS" || !rv || !$("t-review").classList.contains("on")) return;
  e.preventDefault();
  if (e.repeat || document.querySelector(".modal:not([hidden])")) return;   // открыт вопрос – не применять поверх
  saveReview();
});
$("rvFind").onclick = () => { if (rv) rv.ed.find("replace"); };
$("rvFlag").onclick = () => { if (rv) rv.ed.nextFlag(); };
$("rvReset").onclick = async () => { const x = rv; if (x && await ask("Сбросить все правки?", "Сбросить", "Расшифровка станет такой, как была до них") && rvs.get(x.id) === x) x.ed.reset(); };

// голос под именем не похож на сохранённый: тот же человек или другой с тем же именем
let nsId = "";   // чья вкладка правок спрашивает
function askNamesakes(list, id) {
  nsId = id;
  const box = $("nsList");
  box.innerHTML = "";
  list.forEach(u => {
    const d = document.createElement("div");
    d.className = "ns"; d.dataset.name = u.name;
    d.innerHTML = `<div class="q">Голос «<b></b>» не похож на сохранённый голос с этим именем</div>
      <div class="ch"><button data-a="same">Тот же человек</button><button data-a="other">Другой человек</button></div>
      <input type="text" hidden maxlength="200" spellcheck="false">`;
    d.querySelector("b").textContent = u.name;
    const inp = d.querySelector("input");
    d.querySelectorAll("[data-a]").forEach(b => b.onclick = () => {
      d.querySelectorAll("[data-a]").forEach(x => x.classList.toggle("on", x === b));
      d.dataset.a = b.dataset.a;
      inp.hidden = b.dataset.a !== "other";
      if (!inp.hidden) { if (!inp.value) inp.value = u.name + " "; inp.focus(); }
    });
    box.appendChild(d);
  });
  $("nsErr").textContent = "";
  $("nsDlg").hidden = false;
}
$("nsLater").onclick = () => { $("nsDlg").hidden = true; };
$("nsOk").onclick = async () => {
  const answers = {}, err = $("nsErr");
  for (const d of document.querySelectorAll("#nsList .ns")) {
    if (!d.dataset.a) { err.textContent = `«${d.dataset.name}»: тот же человек или другой?`; return; }
    const v = d.dataset.a === "other" ? d.querySelector("input").value.trim() : "";
    if (d.dataset.a === "other" && (!v || v === d.dataset.name)) { err.textContent = `Другое имя для «${d.dataset.name}»`; return; }
    answers[d.dataset.name] = v;
  }
  const r = await api.review_namesakes(nsId, answers);
  if (!r.ok) { err.textContent = r.text; return; }
  $("nsDlg").hidden = true;
  const x = rvs.get(nsId);
  if (x) { x.ed.rename(answers); rvStatus(x, r.text); }   // имена уже в файле правок
  else toast(r.text);
};
