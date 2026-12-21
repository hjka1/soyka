"use strict";
// Каркас окна: события из Python, вкладки, вопросы и сообщения, и прежние экраны – диктофон, правки, настройки.
// Экран «Записи» – queue.js, боковая колонка – side.js, плеер – player.js, редактор правок – review.js.
const $ = id => document.getElementById(id);
const LANG_NAMES = {auto: "Определится сам", ru: "Русский", en: "Английский", uk: "Украинский", be: "Белорусский",
  kk: "Казахский", ky: "Киргизский", uz: "Узбекский", tg: "Таджикский", tk: "Туркменский", az: "Азербайджанский",
  hy: "Армянский", ka: "Грузинский", tt: "Татарский", ba: "Башкирский", de: "Немецкий", fr: "Французский",
  es: "Испанский", it: "Итальянский", pt: "Португальский", nl: "Нидерландский", pl: "Польский", ro: "Румынский",
  cs: "Чешский", tr: "Турецкий", he: "Иврит", ar: "Арабский", zh: "Китайский", ja: "Японский", ko: "Корейский"};

let api = null, info = null, snap = null, voices = [], modelRows = [];
let live = {};             // id -> {stages, index, frac, what, top}: прогресс записи в работе; top – доля, ниже которой она не опускается
let statusText = "";       // последнее сообщение status.py: скачивание, загрузка модели
let fatalOff = () => {};   // убрать сообщение, почему очередь не пошла
let shownSettingsError = "";

const I = saysoUI.icon;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const hms = s => { s = Math.max(0, Math.round(s || 0)); return [s / 3600 | 0, (s % 3600) / 60 | 0, s % 60].map(v => String(v).padStart(2, "0")).join(":"); };
const ms = s => { s = Math.max(0, Math.round(s || 0)); return s >= 3600 ? hms(s) : `${s / 60 | 0}:${String(s % 60).padStart(2, "0")}`; };
function plural(n, a, b, c) { n = Math.abs(n) % 100; if (n > 10 && n < 20) return c; n %= 10; return n === 1 ? a : n >= 2 && n <= 4 ? b : c; }
const toast = (msg, error = false) => { if (msg) saysoUI.toast(msg, {error}); };
const ask = (title, yes, text = "", danger = true) => saysoUI.ask(title, text, yes, {danger});   // -> Promise: согласились ли
function ask3(title, text, mid, yes) {   // -> Promise: "" (отмена), "mid" или "yes"
  return new Promise(resolve => {
    const d = document.createElement("dialog");
    d.className = "s-dialog s-app";
    d.innerHTML = `<h2>${esc(title)}</h2><p>${esc(text)}</p><footer class="three"><button class="s-btn" autofocus value="">Отмена</button><button class="s-btn" value="mid">${esc(mid)}</button><button class="s-btn primary" value="yes">${esc(yes)}</button></footer>`;
    document.body.append(d);
    d.onclick = e => { const b = e.target.closest("button"); if (b) d.close(b.value); else if (e.target === d) d.close(""); };
    d.onclose = () => { resolve(d.returnValue); setTimeout(() => d.remove(), 220); };
    d.showModal();
  });
}
// под открытым окном клавиши остального окна (Ctrl+S, Ctrl+F, пробел) не действуют
document.body.addEventListener("keydown", e => { if (e.target.closest("dialog[open]")) e.stopPropagation(); });
const split = n => { const i = n.lastIndexOf("."); return i > 0 ? [n.slice(0, i), n.slice(i)] : [n, ""]; };

// ---------------------------------------------------------------- события из Python
window.sayso = {
  event(e) {
    const id = e.id;
    switch (e.type) {
      case "start": { if (ended === id) ended = ""; const it = snap && itemOf(id); live[id] = {stages: [], index: 0, frac: 0, what: "", top: it && it.state === "paused" && it.total ? it.pos / it.total : 0}; refresh(); break; }
      case "stages": if (live[id]) live[id].stages = e.stages; renderRunning(); break;
      case "stage": if (live[id]) Object.assign(live[id], {index: e.index, frac: 0, what: ""}); renderRunning(); break;
      case "progress": if (live[id]) Object.assign(live[id], {frac: e.frac, what: e.what}); renderRunning(); break;
      case "status": setStatus(e.text); break;
      case "loading": fatalOff(); setStatus("Загружаю модель в память…"); refresh(); break;
      case "loaded": setStatus(""); break;
      case "done":   // распознавание могло пополнить голоса; минуты – до списка, чтобы счётчик не сходил назад
        Promise.all([loadTotals(id), loadPeople()]).then(() => { delete live[id]; return refresh(); }).then(() => cheer(id)); break;
      case "skipped": delete live[id]; refresh(); break;
      case "stopped": delete live[id]; refresh(); break;
      case "error": delete live[id]; if (tabNow !== "t-queue") toast("Ошибка: " + e.text); refresh(); break;
      case "fatal": setStatus(""); fatalOff(); fatalOff = saysoUI.toast(e.text, {error: true}); refresh(); break;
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
      case "paused": case "resumed": case "renamed": case "idle": refresh(); break;
    }
  },
};

window.addEventListener("pywebviewready", async () => {
  api = window.pywebview.api;
  api.review_close();   // окно перезагрузилось: вкладки правок нет
  await Promise.all([loadModels(), loadPeople(), loadSettings(true), loadTotals()]);   // до списка записей: в нём названия моделей, цвета людей и минуты
  await refresh();
  loadRec();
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
  drawQueue(); drawFoot(); drawOptions(); syncPlayer(); renderRecJob();
  drawMore();
  if (s.settings_error && s.settings_error !== shownSettingsError) toast(shownSettingsError = s.settings_error, true);
}
function setStatus(text) { statusText = text; if (snap) drawFootText(); }
async function loadPeople() { setPeople(await api.people()); }
function setPeople(list) { voices = list; renderVoices(); if (snap) drawQueue(); }   // у людей в записях – свои цвета

// ---------------------------------------------------------------- вкладки
let tabNow = "t-queue";
const PANES = ["t-queue", "t-rec", "t-review"], tabBtn = () => tabNow === "t-review" ? rv && rv.tab.firstChild : document.querySelector(`#tabs [data-tab="${tabNow}"]`);
function showTab(id) {
  tabNow = id;
  if (tabBtn()) saysoUI.choose(tabBtn());
  $("win").classList.toggle("wide", id === "t-review");
  document.querySelectorAll(".side-in").forEach(s => { const on = s.dataset.for === id; if (on && s.hidden) saysoUI.move(s, {opacity: [0, 1]}, {duration: 200}); if (id !== "t-review") s.hidden = !on; });
  // плеер один: в правках – под расшифровкой, иначе – под очередью
  if (id === "t-review") $("rvPlayerSlot").append($("player")); else if ($("player").parentNode !== $("t-queue")) $("foot").before($("player"));
  saysoUI.slide($("main"), PANES.indexOf(id));
  if (id === "t-rec" && api && !rec.recording) loadRec();   // микрофон могли подключить
  if (id === "t-queue") fitRows();
}
document.querySelectorAll("#tabs [data-tab]").forEach(b => b.onclick = () => showTab(b.dataset.tab));
const placeTabs = () => saysoUI.place($("tabs"), true);
addEventListener("resize", placeTabs); document.fonts.ready.then(placeTabs);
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
$("recSpeakers").onchange = () => { localStorage.setItem("sayso-rec-speakers", $("recSpeakers").checked ? "1" : "0"); drawNeeds(); };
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
      + ((it.versions || []).some(v => v.tag === it.result && v.review) ? `<button class="small" data-rj="page">Правки</button>` : "")
      + `<button class="small" data-rj="text">Текст</button><button class="small" data-rj="folder">Папка</button>`;
    if (recFinal !== it.id) showRecFinal(it.id);
  } else if (it && it.state === "error") {
    html = `<span class="badge b-error">Ошибка</span> ${esc(it.error)} <button class="small" data-rj="retry">Повторить</button>`;
  } else if (it && it.state === "paused") html = "Остановлено";
  else if (it && it.state === "queued") html = snap.paused ? "В очереди, очередь на паузе" : "В очереди";
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
}
$("recJob").onclick = async e => {
  const b = e.target.closest("[data-rj]"), it = b && snap.items.find(x => x.id === recJob);
  if (!it) return;
  if (b.dataset.rj === "retry") { await api.retry(it.id); if (!snap.busy) toast(await api.start()); refresh(); }
  else if (b.dataset.rj === "page") openReview(it, it.result);
  else toast(await (b.dataset.rj === "text" ? api.open_text(it.id) : api.open_folder(it.id)));
};
const hm = n => { n = Math.floor(n || 0); return `${n / 3600 | 0}:${String((n / 60 | 0) % 60).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`; };
function onAir(on) {   // идёт запись: красная точка и время на вкладке; открытые правки справа от неё доезжают, а не прыгают
  const b = document.querySelector('#tabs [data-tab="t-rec"]');
  if (b.classList.contains("on-air") === on) return;
  const tabs = [...document.querySelectorAll(".etab")], was = tabs.map(e => e.getBoundingClientRect().left);
  b.classList.toggle("on-air", on); $("recT").textContent = on ? hm(0) : "";
  on ? b.setAttribute("aria-label", "Диктофон, идёт запись") : b.removeAttribute("aria-label");
  saysoUI.place($("tabs"));
  tabs.forEach((e, i) => { const d = was[i] - e.getBoundingClientRect().left; if (d) saysoUI.move(e, {transform: [`translateX(${d}px)`, "none"]}, {duration: 350, easing: saysoUI.ease("spring")}); });
}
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
  $("clock").textContent = hms(rec.recording ? Math.floor(rec.sec) : 0);
  onAir(rec.recording); $("recT").textContent = rec.recording ? hm(rec.sec) : "";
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
  liveNeed = r.need ? r.need.replace("row-", "") : "";   // модели нет: под переключателем – «Скачать»
  $("liveNote").textContent = r.need ? r.error : quiet ? "" : r.error || ""; drawNeeds();
  if (!r.on && !r.need && quiet) localStorage.setItem("sayso-live", "0");
  renderLiveMode();
}
$("liveOn").onchange = () => setLive($("liveOn").checked);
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
  $("liveNote").textContent = why; dropDrafts(); renderLiveMode();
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

// ---------------------------------------------------------------- «Я»: имя пользователя
let meFirst = false, meDone = false;
function askMe(first) {   // first – первый запуск: «Пропустить»; потом – из «Людей», «Отмена»
  meFirst = first; meDone = false;
  $("helloT").textContent = first ? "Как вас зовут?" : "Ваше имя";
  $("helloNo").textContent = first ? "Пропустить" : "Отмена";
  $("helloIn").value = ""; helloBad("");
  $("hello").showModal(); $("helloIn").focus();
}
function helloBad(text) { $("helloErr").textContent = text; $("helloIn").parentNode.classList.toggle("bad", !!text); if (text) $("helloIn").focus(); }
async function saveMe(name, sure = false) {
  const r = await api.set_me(name, sure);
  if (r.confirm) {   // вопрос вместо окна, а не поверх него
    meDone = true; $("hello").close();
    if (await ask(r.confirm, "Да, мой", "", false)) return saveMe(name, true);
    meDone = false; $("hello").showModal(); helloBad("Выберите другое имя"); $("helloIn").select(); return;
  }
  if (r.error) { if (!$("hello").open) $("hello").showModal(); meDone = false; return helloBad(r.error); }
  meDone = true; $("hello").close(); setPeople(r.people); refresh();
}
$("helloOk").onclick = () => { const v = $("helloIn").value.trim(); v ? saveMe(v) : helloBad("Введите имя"); };
$("helloNo").onclick = () => $("hello").close();
$("helloIn").oninput = () => helloBad("");
$("helloIn").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); $("helloOk").click(); } };
$("hello").addEventListener("close", () => { if (meFirst && !meDone) { meDone = true; saveMe(""); } });   // «Пропустить» и Esc: больше не спрашивать

// ---------------------------------------------------------------- справка «?»
// одна всплывающая подсказка поверх окна: боковая панель прокручивается и обрезала бы вложенную
const tipLayer = document.createElement("div"), tipBox = document.createElement("div");
tipLayer.className = "old layer"; tipLayer.append(tipBox); document.body.append(tipLayer);
tipBox.className = "tip"; tipBox.popover = "manual"; tipBox.style.margin = 0; tipBox.style.inset = "auto"; tipBox.setAttribute("role", "tooltip");   // popover: поверх окна настроек
function showTip(h) {
  tipBox.innerHTML = $(h.dataset.help).innerHTML;
  if (tipBox.matches(":popover-open")) tipBox.hidePopover();   // поднять над окном, открытым позже
  tipBox.showPopover();
  const r = h.getBoundingClientRect(), w = tipBox.offsetWidth, ht = tipBox.offsetHeight;
  const left = Math.max(8, Math.min(r.left - 10, innerWidth - w - 8));
  const top = Math.max(8, r.bottom + 6 + ht > innerHeight - 8 ? r.top - 6 - ht : r.bottom + 6);
  tipBox.style.left = left + "px"; tipBox.style.top = top + "px";
}
$("tip-review").innerHTML = SaysoReview.HELP;   // шпаргалка правок – от общего редактора
document.querySelectorAll(".hint").forEach(h => {
  h.setAttribute("aria-describedby", h.dataset.help);   // текст справки – и для экранного диктора
  h.onmouseenter = h.onfocus = () => showTip(h);
  h.onmouseleave = h.onblur = () => { if (tipBox.matches(":popover-open")) tipBox.hidePopover(); };
  h.onclick = () => showTip(h);
});
addEventListener("keydown", e => {   // Esc сначала убирает подсказку и только потом закрывает окно под ней
  if (e.key === "Escape" && tipBox.matches(":popover-open")) { e.preventDefault(); e.stopPropagation(); tipBox.hidePopover(); }
}, true);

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
  const x = {id: r.id, rec: it.id, tag, ed: null, el: document.createElement("div"), tab: document.createElement("span"),
    title: `${r.title} · ${modelTitle(tag)}`, status: "", onTime: null, savedEdits: -1, draftTimer: null, draftBody: undefined};
  x.el.className = "rv-ed";
  $("rvEditors").appendChild(x.el);
  x.tab.className = "etab";
  x.tab.innerHTML = `<button role="tab" aria-selected="false">${I("pencil")}<span data-full>${esc((it.reviews || []).length > 1 ? x.title : r.title)}</span></button><button class="s-tab-x" data-tip="Закрыть правки" aria-label="Закрыть правки">${I("x")}</button>`;
  x.tab.firstChild.onclick = () => showReview(x.id);
  x.tab.lastChild.onclick = () => closeReview(x.id);
  $("tabs").append(x.tab);
  saysoUI.move(x.tab, {opacity: [0, 1], transform: ["translateX(-12px)", "none"]}, {duration: 350, easing: saysoUI.ease("spring")});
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
}
function rvStatus(x, t) {
  x.status = t;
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
async function closeReview(id) {   // -> true, если закрыли
  const x = rvs.get(id);
  if (!x) return true;
  if (rvDirty(x)) {
    if (rv !== x || tabNow !== "t-review") showReview(id);   // спрашивают про эту – её и видно
    const how = await ask3("Применить правки?", "Черновик подхватится, когда снова откроете запись", "Оставить черновиком", "Применить");
    if (!how || (how === "yes" && !await saveReview(x))) return false;
  }
  await flushDraft(x);   // «оставить черновиком»: подхватится при следующем открытии
  if (rvs.get(id) !== x) return true;
  api.review_close(id);
  rvs.delete(id); x.ed.destroy(); x.el.remove(); x.tab.remove();
  if (rv === x) {   // закрыли показанную: соседняя вкладка правок, иначе очередь
    rv = null;
    const next = [...rvs.values()].pop();
    if (tabNow === "t-review") next ? showReview(next.id) : showTab("t-queue");
  }
  saysoUI.place($("tabs"));
  return true;
}
$("rvSave").onclick = () => saveReview();
document.addEventListener("keydown", e => {   // Ctrl+S во вкладке правок – «Применить»
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.code !== "KeyS" || !rv || tabNow !== "t-review") return;
  e.preventDefault();
  if (e.repeat || document.querySelector("dialog[open]")) return;   // открыт вопрос – не применять поверх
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
  if (!$("nsDlg").open) $("nsDlg").showModal();
}
$("nsLater").onclick = () => $("nsDlg").close();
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
  $("nsDlg").close();
  const x = rvs.get(nsId);
  if (x) { x.ed.rename(answers); rvStatus(x, r.text); }   // имена уже в файле правок
  else toast(r.text);
};
