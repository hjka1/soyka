"use strict";
// Боковая колонка: чем распознавать (модель, устройство, язык, «Спикеры»), чего для этого не хватает – скачать
// на месте, и счётчик распознанного в нижнем углу. Данные – snap и info из app.js.

// ---------------------------------------------------------------- списки
// один вариант: поле остаётся на месте, но без стрелки и не нажимается – выбирать не из чего
function choice(id, opts, value, {off = "", none = "…", pick} = {}) {   // opts: [{id, text, note}] и "-"; off – почему сейчас нельзя
  const b = $(id), cur = opts.find(o => o.id === value), one = opts.filter(o => o !== "-").length < 2, span = b.querySelector("span");
  const text = cur ? cur.text : none;
  if (span.textContent !== text) span.textContent = text;
  b.disabled = !!off || !cur;
  b.toggleAttribute("data-single", one); b.tabIndex = one ? -1 : 0;
  one ? b.removeAttribute("aria-haspopup") : b.setAttribute("aria-haspopup", "listbox");
  b.onclick = () => { if (!one) saysoUI.pop(b, opts, {role: "listbox", value: text, pick: (t, o) => { if (o.id !== value) pick(o.id); }}); };
  tip(b.closest(".s-field"), off);
}
const tip = (e, text) => { if (!e) return; if (text) e.dataset.tip = text; else delete e.dataset.tip; };   // недоступная кнопка подсказку не покажет – её показывает поле
const curModel = () => info.models.find(m => m.key === snap.model_key) || info.models[0];

function drawOptions() {
  const o = snap.options, off = snap.busy ? "Меняется, когда очередь стоит" : "";
  $("qRoles").checked = o.speakers; $("qRoles").disabled = snap.busy; tip($("qRoles").closest(".opt"), off);
  if (info) {
    const m = curModel();
    const models = modelChoices();
    // устройство и язык под модель подбирает catalog.fit_options – то же правило, что у модели по умолчанию
    choice("qModel", models, m.key, {off, pick: async key => { toast(await api.choose_model(key)); refresh(); }});
    // недоступных в списке нет; выбранное раньше и пропавшее (вынули видеокарту) остаётся, чтобы было видно, что выбрано
    choice("qDev", m.devices.filter(d => d.ok || d.setup || d.key === o.device).map(d => ({id: d.key, text: d.title + (d.ok || d.setup ? "" : " – недоступна")})),
      o.device, {off, pick: device => setOptions({device})});
    const dev = m.devices.find(d => d.key === o.device);
    $("devNote").textContent = dev && dev.note && !lack("device") ? dev.note : "";
    tip($("qDev").closest(".s-field"), off || dev && dev.full);   // полное имя видеокарты: в списке – короткое
    const langs = langOrder(m.languages || Object.keys(LANG_NAMES));
    choice("qLang", langs.map(c => ({id: c, text: LANG_NAMES[c] || c})), langs.includes(o.lang) ? o.lang : langs[0], {off, pick: lang => setOptions({lang})});
  }
  drawNeeds();
}
// «Определится сам», русский, английский, дальше по алфавиту
function langOrder(codes) {
  const top = ["auto", "ru", "en"].filter(c => codes.includes(c)), name = c => LANG_NAMES[c] || c;
  return [...top, ...codes.filter(c => !top.includes(c)).sort((a, b) => name(a).localeCompare(name(b), "ru"))];
}
async function setOptions(changes) { toast(await api.set_options(changes)); refresh(); }
$("qRoles").onchange = async e => {   // плашки с числом участников у ждущих записей появляются и уходят вместе с переключателем
  const on = e.target.checked, nums = () => [...document.querySelectorAll("#queue button.num")];
  const go = k => nums().map((b, i) => saysoUI.move(b, {opacity: k ? [0, 1] : [1, 0], transform: k ? ["scale(.8)", "none"] : ["none", "scale(.8)"]},
    {duration: k ? 350 : 150, delay: i * 30, easing: saysoUI.ease(k ? "spring" : "ease-out"), fill: "both"}));
  if (!on) go(false);
  toast(await api.set_options({speakers: on})); await refresh();
  if (!on) nums().forEach(b => b.getAnimations().forEach(a => a.cancel()));   // остались: у записи свои «Спикеры» или менять нельзя
  if (on) go(true);
};

// ---------------------------------------------------------------- чего не хватает: «Скачать» под своим полем
let dl = {jobs: [], pct: 0, auto: false};   // очередь скачивания: первая качается, остальные ждут; auto – потом начнётся распознавание
let got = "", liveNeed = "";                // только что скачалась; чего не хватило «Тексту на ходу»
const lack = field => (snap && snap.missing || []).find(x => x.field === field);
const rowNeed = key => { const r = modelRows.find(x => x.key === key); return r && !r.downloaded ? r : null; };
const WANT = {   // место -> {key, mb} или ничего
  model: () => lack("model"), device: () => lack("device"), speakers: () => lack("speakers"),
  live: () => liveNeed && rowNeed(liveNeed),
  rec: () => $("recSpeakers").checked && rowNeed("roles"),   // «Спикеры» после записи считает очередь: сказать до записи, а не после «Стоп»
};
const NEED_WHAT = {device: x => x.what, speakers: () => "модели голоса", rec: () => "модели голоса", live: x => x.title};
const nopeBtn = key => `<button class="s-btn ghost icon sm" data-nope="${esc(key)}" data-tip="Отменить" aria-label="Отменить скачивание">${I("x")}</button>`;
function loadHtml(key) {
  return dl.jobs[0] === key ? `<div class="load"><div class="s-bar live"><i></i></div><span data-pct></span>${nopeBtn(key)}</div>`
    : `<div class="load wait"><span>Ждёт</span>${nopeBtn(key)}</div>`;
}
function drawNeeds() {   // строки появляются и уходят сами, меняются только при смене состояния
  document.querySelectorAll(".need").forEach(e => {
    const x = WANT[e.dataset.need](), kind = !x ? "" : dl.jobs[0] === x.key ? "load" : dl.jobs.includes(x.key) ? "wait" : "get";
    const now = kind && `${kind}|${x.key}`, was = e.dataset.k || "";
    if (was === now) return;
    const ready = !x && got && was === "load|" + got, held = e.contains(document.activeElement);
    e.dataset.k = now; clearTimeout(e._t);
    if (ready) {
      e.innerHTML = `<span class="s-state"></span>`; saysoUI.done(e.firstChild, "Скачано");
      e._t = setTimeout(() => { if (!e.dataset.k) fold(e, false); }, 1500); return;
    }
    if (!kind) return fold(e, false);
    e.innerHTML = kind === "get" ? `<button class="s-btn sm" data-get="${esc(x.key)}">${I("download")}Скачать${NEED_WHAT[e.dataset.need] ? " " + esc(NEED_WHAT[e.dataset.need](x)) : ""}<span class="mb">${sizeText(x.mb)}</span></button>` : loadHtml(x.key);
    if (held) e.querySelector("button").focus();
    if (!was) fold(e, true);
  });
  drawPct();
}
function fold(e, on) {   // высота вместе с отступом: то, что ниже, едет, а не прыгает
  const c = getComputedStyle(e), h = e.hidden ? 0 : e.offsetHeight, o = e.hidden ? 0 : +c.opacity, pad = e.hidden ? "0px" : c.paddingTop;   // с того места, где она сейчас
  e.getAnimations().forEach(a => a.cancel());
  if (!on && e.hidden) return;
  e.hidden = false;
  const full = e.offsetHeight, end = () => { e.style.overflow = ""; if (!on) { e.hidden = true; e.innerHTML = ""; } };
  if (!e.offsetParent) return end();
  e.style.overflow = "clip";
  saysoUI.move(e, {height: [h + "px", (on ? full : 0) + "px"], paddingTop: [pad, on ? "8px" : "0px"], opacity: [o, on ? 1 : 0]},
    {duration: on ? 350 : 200, easing: saysoUI.ease(on ? "spring" : "ease-out")}).finished.then(end, () => {});
}
function drawPct() {
  document.querySelectorAll("[data-pct]").forEach(s => {
    s.closest(".load").querySelector(".s-bar i").style.transform = `scaleX(${dl.pct / 100})`; saysoUI.roll(s, dl.pct + " %");
  });
}
async function getModel(key) { const msg = await api.download_model(key); if (msg) { toast(msg); loadModels(); } }
document.addEventListener("click", e => {
  const get = e.target.closest("[data-get]"), nope = e.target.closest("[data-nope]");
  if (get) getModel(get.dataset.get); else if (nope) api.cancel_download(nope.dataset.nope);
});
function setDownloads(d) {   // событие download или snapshot: одна и та же закачка видна под полем, в настройках и под очередью
  const same = d.jobs.join() === dl.jobs.join() && d.auto === dl.auto;
  dl = d;
  if (same) { drawPct(); document.querySelectorAll("[data-load]").forEach(e => { e.textContent = dl.pct; }); return; }
  drawNeeds(); renderModels(); if (snap) drawFoot();
}

// ---------------------------------------------------------------- сколько распознано за всё время
// пока запись в работе, минуты прибавляются на глазах: к готовым – прослушанная часть начатых
const total = $("total"), sum = $("sum"), tide = $("tide"), DAYS = 56;
let byDay = {}, hot = -1, shownMin = -1;   // день -> секунд; день под мышью; сколько минут написано
const span = m => `${m / 60 | 0} ч ${String(m % 60).padStart(2, "0")} мин`;
const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const dayAt = i => { const d = new Date(); d.setDate(d.getDate() - DAYS + 1 + i); return d; };
const dayName = i => i === DAYS - 1 ? "сегодня" : dayAt(i).toLocaleDateString("ru", {day: "numeric", month: "long"});
let ended = "";   // дораспознанная запись: её минуты уже в byDay, а список ещё прежний
const partSec = () => !snap ? 0 : snap.items.reduce((s, x) => s + (x.id === ended ? 0 : x.duration || 0) * (x.state === "running" ? share(x) : x.state === "paused" && x.total ? x.pos / x.total : 0), 0);
const allMin = () => (Object.values(byDay).reduce((s, v) => s + v, 0) + partSec()) / 60 | 0;
const dayMin = i => ((byDay[iso(dayAt(i))] || 0) + (i === DAYS - 1 ? partSec() : 0)) / 60 | 0;
const big = t => { const b = $("sumNow"); saysoUI.roll(b, t); [...b.children].forEach((s, i) => s.classList.toggle("u", !/\d/.test(t[i]))); };
const calmNow = () => document.documentElement.dataset.motion === "less";
async function loadTotals(id) { const t = await api.totals(); byDay = t; if (id) ended = id; }
function drawTotal() {
  const m = allMin(), busy = !!(snap && snap.running && !snap.paused);
  total.classList.toggle("busy", busy);
  if (m === shownMin) return;
  const step = shownMin >= 0 && m > shownMin, hour = step && m % 60 === 0; shownMin = m;
  saysoUI.roll($("totalNow"), span(m)); total.setAttribute("aria-label", `Распознано за всё время: ${span(m)}`);
  if (busy && step) { total.classList.remove("beat"); total.offsetWidth; total.classList.add("beat"); }
  const shown = sum.matches(":popover-open");
  if (shown) { tideH(); if (hot < 0) big(span(m)); else if (hot === DAYS - 1) big(span(dayMin(hot))); }
  // ровный час: цифры волной подпрыгивают
  if (hour && !calmNow()) [$("totalNow"), shown && hot < 0 && $("sumNow")].forEach(b => b && [...b.children].forEach((c, i) =>
    c.animate({transform: ["none", "translateY(-30%)", "none"], color: ["inherit", "var(--accent)", "inherit"]}, {duration: 620, delay: 250 + i * 45, easing: "ease-in-out"})));
}
tide.innerHTML = "<i></i>".repeat(DAYS);
function tideH() {
  const m = Array.from({length: DAYS}, (_, i) => dayMin(i)), top = Math.max(...m) || 1;
  [...tide.children].forEach((e, i) => e.style.setProperty("--h", m[i] / top * 100 + "%"));
}
function showDay(i) {   // день под мышью: большое число перелистывается на него и обратно
  if (i === hot) return;
  hot = i; tide.classList.toggle("hot", i >= 0); [...tide.children].forEach((e, k) => e.classList.toggle("hot", k === i));
  big(span(i < 0 ? allMin() : dayMin(i))); $("sumSay").textContent = i < 0 ? "распознано за всё время" : dayName(i);
}
tide.addEventListener("pointermove", e => { const r = tide.getBoundingClientRect(); showDay(Math.max(0, Math.min(DAYS - 1, (e.clientX - r.left) / r.width * DAYS | 0))); });
tide.addEventListener("pointerleave", () => showDay(-1));
tide.addEventListener("blur", () => showDay(-1));
tide.addEventListener("keydown", e => {
  const n = {ArrowLeft: hot < 0 ? DAYS - 1 : hot - 1, ArrowRight: hot + 1, Home: 0, End: DAYS - 1}[e.key];
  if (n !== undefined) { e.preventDefault(); showDay(Math.max(0, Math.min(DAYS - 1, n))); }
});
let sumT = [];   // шаги набегания числа: при новом открытии прежние не должны догонять
sum.addEventListener("beforetoggle", e => {
  sumT.forEach(clearTimeout); sumT = [];
  if (e.newState !== "open") return;
  const back = +getComputedStyle(sum).opacity > .05;   // открыли, пока гасла: число и столбики уже на месте – не набегать заново
  const r = total.getBoundingClientRect(), all = allMin(), zero = k => { const m = all * k | 0; return `${String(m / 60 | 0).padStart(String(all / 60 | 0).length, "0")} ч ${String(m % 60).padStart(2, "0")} мин`; };
  sum.style.left = Math.max(8, r.right - 320) + "px"; sum.style.bottom = innerHeight - r.top + 8 + "px";
  hot = -1; tide.classList.remove("hot"); $("sumSay").textContent = "распознано за всё время"; $("sumFrom").textContent = dayName(0); tideH();
  // число набегает до итога, волна проходит слева направо
  const now = $("sumNow"); now.className = "s-clock"; now.innerHTML = ""; delete now.dataset.v; big(calmNow() || back ? span(all) : zero(0));
  if (calmNow() || back) return;
  sumT = [.45, .75, .92, 1].map((k, i) => setTimeout(() => { if (sum.matches(":popover-open") && hot < 0) big(k === 1 ? span(allMin()) : zero(k)); }, 90 + i * 110));
  [...tide.children].forEach((b, i) => saysoUI.move(b, {transform: ["scaleY(.04)", "none"], opacity: [.2, 1]}, {duration: 600, delay: 60 + i * 9, easing: saysoUI.ease("spring-pop")}));
});
sum.addEventListener("toggle", e => total.setAttribute("aria-expanded", String(e.newState === "open")));
