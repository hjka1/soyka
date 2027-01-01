"use strict";
// Экран «Записи»: строки очереди, их порядок, новые файлы и кнопки под очередью. Данные – snap из app.js; строка живёт,
// пока запись в очереди, и перерисовывается, только если изменилась, – поэтому движение не обрывается, а фокус не теряется.
const rows = new Map();     // id записи -> её строка
const opened = new Set();   // у каких записей раскрыт список расшифровок
const renameErr = {};       // id -> {msg, busy, name}: ошибка переименования, пока её не закрыли
const returning = new Set();   // возвращаются «Вернуть»
let editing = "", lift = null, drawn = false;
let landed = null;   // большая карточка перелетает: досрочно закончить перелёт
let bigNow = "", turning = null;   // чья карточка сейчас большая; она меняется прямо сейчас – обещание, что новая уже на экране
const itemOf = id => snap && snap.items.find(x => x.id === id);
// большая карточка – у записи в работе; очередь остановлена – у первой, что на паузе
const bigId = () => { const x = snap && (itemOf(snap.running) || snap.items.find(x => x.state === "paused")); return x ? x.id : ""; };
const doneOf = it => it.state === "running" ? share(it) : it.total ? it.pos / it.total : 0;
// расшифровки моделей, которых в программе уже нет
const OLD = {"gigaam-v4-rnnt": "GigaAM v4 RNN-T", "gigaam-v4-ctc": "GigaAM v4 CTC"};
const modelTitle = t => ((info && info.models.find(m => m.key === t)) || modelRows.find(r => r.key === t) || {}).title || OLD[t] || t;

// ---------------------------------------------------------------- слова
const long = n => { n = Math.round(n); const h = n / 3600 | 0, m = Math.round(n % 3600 / 60); return n < 60 ? T`${n} с` : m === 60 ? T`${h + 1} ч 0 мин` : (h ? T`${h} ч ` : "") + T`${m} мин`; };
function whenText(sec) {   // «сегодня, 12:40», «вчера, 18:20», «12 декабря, 9:15»
  const d = new Date(sec * 1000), now = new Date(), was = new Date(); was.setDate(now.getDate() - 1);
  const day = iso(d) === iso(now) ? T("сегодня") : iso(d) === iso(was) ? T("вчера")
    : d.toLocaleDateString(LOCALE, {day: "numeric", month: "long", ...(d.getFullYear() === now.getFullYear() ? {} : {year: "numeric"})}).replace(/\sг\.$/, "");
  return `${day}, ${clock(d)}`;
}
// сколько записи в работе уже сделано, 0–1: этапы – по тому, сколько обычно занимают; назад не идёт
const WEIGHT = {"Подготовка аудио": 3, "Распознавание": 60, "Разметка голосов": 25, "Уточнение голосов": 12};   // названия этапов – от программы
function share(it) {
  const l = live[it.id];
  if (!l) return 0;
  const w = l.stages.map(x => WEIGHT[x] || 10), all = w.reduce((s, x) => s + x, 0);
  if (all) l.top = Math.max(l.top, Math.min(1, (w.slice(0, l.index).reduce((s, x) => s + x, 0) + (w[l.index] || 0) * Math.min(l.frac, 1)) / all));
  return l.top;
}

// ---------------------------------------------------------------- строка
const state = (cls, icon, text) => `<span class="s-state ${cls}">${icon}<span>${text}</span></span>`;
const stateText = html => html.replace(/<[^>]*>/g, "");   // в узком окне от состояния остаётся значок, слова – в подсказке
function stateHtml(it) {
  const s = it.state, l = live[it.id];
  if (s === "running") return snap.stopping ? state("warn", I("loader-circle", "s-spin"), T("Останавливается…"))
    : snap.paused ? state("warn", I("pause"), T("На паузе")) : state("run", "<i></i>", l && l.stages.length ? T("Распознаётся") : T("Запуск…"));
  if (s === "paused") return state("warn", I("pause"), T("На паузе"));
  if (s === "missing") return state("warn", I("triangle-alert"), T("Нет файла"));
  if (s === "error") return state("err", I("circle-x"), T("Ошибка"));
  if (s === "done") return state("ok", I("circle-check"), T("Готово"));
  if (s === "unknown") return state("warn", I("triangle-alert"), T("Ошибка настроек"));
  return state("", I("clock"), T("В очереди"));
}
// цвет – по номеру k в записи, как в её расшифровке; кого в ней нет – серая точка
function chip(name, k, more = "") {
  return `<span class="s-person" style="--v:var(${k < 0 ? "--text4" : "--v" + k % 8})"><i></i><span data-full>${esc(name)}${more}</span></span>`;
}
// готовая – кто говорит в расшифровке; ждущая – сколько участников (меняется здесь же) и кого отметили в диктофоне
function crowd(it) {
  if (it.state === "done") return (it.found || []).map((n, i) => chip(n, it.numbers[i])).join("") + (it.lost || []).map(n => chip(n, -1, T(" (не найден)"))).join("");
  if (it.state === "missing" || it.state === "unknown" || !it.uses_speakers) return "";
  const n = it.clusters > 0 ? it.clusters : 0, can = !it.people_block;
  return (can ? `<button class="s-person num" data-do="num" data-tip="${T`Участников`}" aria-haspopup="listbox" aria-expanded="false" aria-label="${T`Участников: ${n || T("авто")}`}">${I("users")}${n || T("Авто")}</button>`
    : n ? `<span class="s-person num" data-tip="${T`Участников`}">${I("users")}${n}</span>` : "")
    + it.people.map((p, k) => can ? chip(p, k).replace(/<\/span>$/, `<button data-do="unperson" data-name="${esc(p)}" data-tip="${T`Убрать`}" aria-label="${T`Убрать: ${esc(p)}`}">${I("x")}</button></span>`) : chip(p, k)).join("");
}
const openBtn = (it, v, ghost) => v.review ? `<button class="s-btn${ghost ? " sm ghost" : ""}" data-do="open" data-tag="${esc(v.tag)}">${T`Открыть`}</button>`
  : `<button class="s-btn${ghost ? " sm ghost" : ""}" data-do="folder" data-tag="${esc(v.tag)}" data-tip="${T`Распознана без спикеров: править нечего, текст – в папке`}">${T`Папка`}</button>`;
const menuBtn = `<button class="s-btn ghost icon" data-do="menu" aria-label="${T`Ещё`}">${I("ellipsis")}</button>`;
const titleHtml = it => `<div class="title"><div class="s-name" data-name="${esc(it.name)}"><span>${esc(it.name)}</span><span></span></div>${it.state === "missing" ? "" : `<button class="pen" data-do="pen" data-tip="${T`Переименовать`}" aria-label="${T`Переименовать ${esc(it.name)}`}">${I("pencil")}</button>`}</div>`;
const timeHtml = it => it.duration ? `<span class="s-meta">${long(it.duration)}</span>` : "";
const WAITS = ["queued", "paused", "error"];   // ещё распознавать: только у них порядок что-то значит. Запись в работе не двигают
const gripHtml = it => WAITS.includes(it.state) ? `<button class="grip" data-do="grip" aria-label="${T`Порядок: ${esc(it.name)}, стрелки вверх и вниз`}">${I("grip-vertical")}</button>` : "";
function bigHtml(it) {   // запись в работе: проценты и волна, которая заполняется слева направо (громкость записи; пока звук не прочитан – ровная)
  return gripHtml(it) + `<div class="now-top"><div style="min-width:0">${titleHtml(it)}<div class="about">${stateHtml(it)}${timeHtml(it)}${crowd(it)}`
    + `<button class="s-btn ghost icon sm" data-do="play" aria-label="${T`Слушать ${esc(it.name)}`}">${I("play")}</button>${menuBtn.replace("icon", "icon sm")}</div></div>`
    + `<div class="pct"><span data-done></span><small>%</small></div></div><canvas class="wave" aria-hidden="true"></canvas><div class="ends"><span data-at></span><span>${it.duration ? hm(it.duration) : ""}</span></div>` + notes(it);
}
function rowHtml(it) {
  const s = it.state, all = it.versions || [], work = s === "running" || s === "paused", done = s === "done";
  const top = done ? all.find(v => v.tag === it.result) || all[0] : null, rest = work ? [] : all.filter(v => v !== top);   // top – какую расшифровку открывает «Открыть»
  const by = top && (all.length > 1 || top.tag !== snap.model_key) ? `<div class="by" data-full>${esc(modelTitle(top.tag))}</div>` : "";
  const fan = rest.length ? `<button class="s-btn ghost icon fan" data-do="fan" aria-expanded="false" aria-label="${T`Другие расшифровки`}">${I("chevron-down")}</button>` : "";
  const vers = rest.length ? `<ul class="vers">${all.map((v, k) => `<li style="--i:${k}"><b>${esc(modelTitle(v.tag))}${v.tag === snap.model_key ? `<span class="s-tag">${T`выбрана`}</span>` : ""}</b><span class="s-meta">${whenText(v.when)}</span><span class="s-row-end">${openBtn(it, v, true)}<button class="s-btn ghost icon sm" data-do="ver" data-tag="${esc(v.tag)}" aria-label="${T`Ещё, ${esc(modelTitle(v.tag))}`}">${I("ellipsis")}</button></span></li>`).join("")}</ul>` : "";
  const inside = work ? `<div class="s-bar warn"><i data-bar></i></div>` : vers;
  return `<div class="s-row-main">${gripHtml(it)}`
    + `<button class="s-play" data-do="play"${s === "missing" ? " disabled" : ""} aria-label="${T`Слушать ${esc(it.name)}`}">${I("play", "solid")}</button>`
    + `<div style="min-width:0">${titleHtml(it)}<div class="about">${timeHtml(it)}${crowd(it)}</div></div>`
    + `<div class="how" data-say="${stateText(stateHtml(it))}${by ? ", " + esc(modelTitle(top.tag)) : ""}">${stateHtml(it)}${by}</div>`
    + `<div class="s-row-end">${fan}${top ? openBtn(it, top) + (canCopy() ? `<span class="s-split">${copyHtml(top.tag)}</span>` : "") : ""}${menuBtn}</div></div>`
    + notes(it) + (inside ? `<div class="s-more"><div><div class="s-more-in">${inside}</div></div></div>` : "");
}
function notes(it) {   // под строкой: почему не распознана и что с именем
  const err = renameErr[it.id] || (it.rename_error ? {msg: it.rename_error, busy: !!it.pending_name} : null), btn = (act, text) => `<button class="s-btn sm" data-do="${act}">${text}</button>`;
  return (it.state === "error" ? `<div class="say-row err"><span>${esc(tr(it.error))}</span>${btn("retry", T("Повторить"))}</div>` : "")
    + (it.pending_name && !it.rename_error && !renameErr[it.id] ? `<div class="say-row"><span>${T`Станет «${esc(it.pending_name)}» после окончания или остановки распознавания`}</span>${btn("rename-cancel", T("Не переименовывать"))}</div>` : "")
    + (err ? `<div class="say-row err"><span>${esc(tr(err.msg))}</span>${err.busy ? btn("rename-retry", T("Повторить")) : ""}${btn("rename-cancel", T("Не переименовывать"))}</div>` : "");
}
function drawRow(it) {
  let e = rows.get(it.id);
  const fresh = !e;
  if (fresh) { e = document.createElement("div"); e.className = "s-row"; e.dataset.id = it.id; rows.set(it.id, e); }
  if (editing === it.id) return e;   // пока имя правят, строку не трогать
  const big = it.id === bigNow, html = big ? bigHtml(it) : rowHtml(it);
  if (e._html !== html) {
    e.classList.toggle("now", big); e.classList.toggle("glass", big);
    const at = !fresh && e.contains(document.activeElement) ? document.activeElement.dataset : null;
    e.innerHTML = html; e._html = html;
    const p = e.querySelector("[data-do=play]"); markPlay(p, it.id === pl.id, true);
    if (at && at.do) { const b = e.querySelector(`[data-do="${at.do}"]${at.tag ? `[data-tag="${CSS.escape(at.tag)}"]` : ""}`) || e.querySelector("[data-do=menu]"); b.focus({preventScroll: true}); }
    if (!fresh && !turning) { e.offsetHeight; fitRow(e); }   // раскрытие полосы – переходом: сначала свёрнутая
  }
  const b = e.querySelector("[data-bar]"), fan = e.querySelector(".fan"), on = !!b || (!!fan && opened.has(it.id));
  if (b) b.style.transform = `scaleX(${doneOf(it)})`;
  if (big) drawBig();
  e.classList.toggle("open", on);
  if (fan) fan.setAttribute("aria-expanded", String(on));
  return e;
}
function drawQueue() {   // -> обещание: список на экране
  if (lift) return Promise.resolve();   // строку несут – список дорисуется, когда отпустят
  if (turning) return turning.then(drawQueue);
  const was = bigNow, now = bigId();
  if (now === was || !drawn || editing || tabNow !== "t-queue" || document.hidden || !soykaUI.springy()) { bigNow = now; putRows(); return Promise.resolve(); }
  return turning = turn(was, now).finally(() => { turning = null; });
}
// запись дораспозналась: большая карточка сжимается в строку, следующая строка вырастает в большую. Участвуют только видимые
async function turn(was, now) {
  if (landed) landed();
  const box = $("queue"), b = $("list").getBoundingClientRect(), seen = () => [...box.children].filter(e => { const r = e.getBoundingClientRect(); return !e.hidden && r.height && r.bottom > b.top - 80 && r.top < b.bottom + 80; });
  const parts = e => [e, ...e.querySelectorAll(".s-name,.about,.pct,.wave,.ends,.s-play,.s-row-end,.s-state,.grip")];
  const tag = () => {   // углы не сплющиваются на лету, только если Motion знает радиус каждого заранее
    for (const e of seen()) {
      e.dataset.layoutId = e.dataset.id; e.style.contentVisibility = "visible"; const r = e.classList.contains("now") ? "26px" : "22px"; e.style.borderRadius = r;
      Motion.animate(e, {borderTopLeftRadius: r, borderTopRightRadius: r, borderBottomLeftRadius: r, borderBottomRightRadius: r}, {duration: 0});
      if (e.dataset.id === was || e.dataset.id === now) parts(e).slice(1).forEach(x => { x.dataset.layout = ""; if (x.matches(".s-name")) x.dataset.layoutId = e.dataset.id + "-n"; });
    }
  };
  tag();
  const go = await Motion.animateLayout(box, () => { bigNow = now; putRows(); tag(); fitRows(); }, soykaUI.spring(.5));
  for (const id of [was, now]) { const e = rows.get(id); if (e) parts(e).slice(1).forEach(x => { if (!x.matches(".s-name")) x.animate({opacity: [0, 0, 1]}, {duration: 420, easing: "ease-out"}); }); }
  const tidy = landed = () => {   // долетели – или строку берут в руку раньше: снова обычные строки. Снимается только то, что поставил перелёт
    if (landed !== tidy) return;
    landed = null; if (go && go.complete) go.complete();
    for (const e of box.children) {
      if (!e.dataset.layoutId) continue;
      delete e.dataset.layoutId;
      e.style.transform = "";
      for (const x of e.querySelectorAll("[data-layout]")) { delete x.dataset.layout; delete x.dataset.layoutId; x.style.transform = x.style.transformOrigin = ""; }
    }
    const strip = () => { if (landed || turning) return; for (const e of box.children) { for (const p of ["content-visibility", "border-radius", "transform-origin", "opacity"]) e.style.removeProperty(p); if (e.style.transform === "none") e.style.transform = ""; } };
    strip(); requestAnimationFrame(() => requestAnimationFrame(strip));   // остановленная Motion пишет последний кадр чуть позже; сдвиг строки в руке не трогать
  };
  Promise.resolve(go && go.finished).catch(() => {}).then(() => setTimeout(tidy, 60));
}
function putRows() {
  const box = $("queue"), fresh = [], ids = new Set(snap.items.map(x => x.id));
  for (const [id, e] of rows) if (!ids.has(id) && !e._gone) { e.remove(); rows.delete(id); opened.delete(id); }
  box.classList.toggle("sort", snap.items.filter(x => WAITS.includes(x.state)).length > 1);   // ручки – когда есть кого с кем поменять
  let prev = null;
  for (const it of snap.items) {
    const add = !rows.has(it.id), e = drawRow(it);
    if (e._gone) { e._gone = false; returning.delete(it.id); soykaUI.back(e); }
    let next = prev ? prev.nextElementSibling : box.firstElementChild;
    while (next && next !== e && next._gone) next = next.nextElementSibling;
    if (next !== e) prev ? prev.after(e) : box.prepend(e);
    if (add) fresh.push(e);
    prev = e;
  }
  empty(); if (!turning) fitRows();
  if (fresh.length && drawn) arrive(fresh);
  drawn = true;
  tick();
}
// пустой список и «отпустите, чтобы добавить» – один экран: тихая волна, которая поднимается навстречу файлам
let over = 0, rise = 0, swell = null, aimX = .5, noneT = 0;   // over – сколько файлов держат над окном; rise – насколько поднялась волна, 0–1; aimX – где держат
function empty() {
  const no = !$("queue").children.length, n = $("none"), show = no || over > 0, pane = $("t-queue");
  $("queue").hidden = no; clearTimeout(noneT); pane.classList.toggle("over", over > 0);
  if (show) { n.classList.remove("off"); if (n.hidden) { n.hidden = false; soykaUI.move(n, {opacity: [0, 1]}, {duration: 180, easing: "ease-out"}); } }
  else { if (!n.hidden) { n.classList.add("off"); noneT = setTimeout(() => { n.hidden = true; }, 200); } return; }
  n.classList.toggle("over", over > 0); n.classList.toggle("lay", over > 0 && !no);
  $("noneT").textContent = over > 1 ? T`Отпустите, чтобы добавить ${over} ${plural(over, T("файл"), T("файла"), T("файлов"))}` : over ? T("Отпустите, чтобы добавить") : T("Перетащите сюда аудио, видео или папку");
  $("noneP").textContent = over ? T("Файлы встанут в конец очереди") : T("m4a, mp3, wav, mp4 и другие");
  drawHush(0);
}
const drawHush = t => glass.hush($("hush"), rise, aimX, calmNow() ? 0 : t);
// Ход приходит рывками, раз в кусок записи, а черта скользит: догоняет пружиной без отскока, и тем медленнее, чем реже вести.
// Отстаёт примерно на одну весть, зато не останавливается между ними. Проценты и время – там, где черта
const ride = {id: "", moves: false, at: 0, speed: 0, goal: 0, news: 0, gap: 1, t: 0};   // news – когда была весть (0 – ещё не было), gap – с между ними, t – последний кадр
function glide(it, goal, t) {
  const same = ride.id === it.id, moves = !!t && it.state === "running" && !snap.paused && !snap.stopping;
  if (same && it.state === "running" && !live[it.id]) return ride.at;   // уже остановлена или готова, а список ещё прежний
  if (!moves || !ride.moves || !same || goal < ride.at) { Object.assign(ride, {id: it.id, moves, at: goal, speed: 0, goal, news: 0, gap: 1, t}); return goal; }
  if (goal !== ride.goal) { if (ride.news) ride.gap += (Math.max(.4, Math.min(20, (t - ride.news) / 1000)) - ride.gap) * .4; ride.goal = goal; ride.news = t; }
  const dt = Math.max(0, t - ride.t) / 1000, k = 2.2 / ride.gap, far = ride.at - goal, push = ride.speed + k * far, e = Math.exp(-k * dt);   // точный шаг: от частоты кадров не зависит
  ride.at = Math.min(goal, goal + (far + push * dt) * e); ride.speed = (ride.speed - k * push * dt) * e; ride.t = t;
  return ride.at;
}
function drawBig(t = calmNow() ? 0 : performance.now()) {   // большая карточка: t – время для дрожи листьев у черты, 0 – без движения; меняется только то, что изменилось
  const it = itemOf(bigNow), e = it && rows.get(it.id), c = e && e.querySelector(".wave");
  if (!c) return;
  const s = glide(it, doneOf(it), t), put = (q, v) => { const x = e.querySelector(q); if (x && x.textContent !== v) x.textContent = v; };
  const pct = String(Math.min(99, Math.floor(s * 100))), wider = pct.length !== e.querySelector("[data-done]").textContent.length;
  put("[data-done]", pct); if (wider && !turning && editing !== it.id) fitRow(e);   // цифр стало больше – имени и участникам меньше места
  put("[data-at]", it.duration ? hm(s * it.duration) : "");
  if (tabNow === "t-queue") glass.wave(c, s, it.id, ride.moves ? ride.t : 0, it.wave);
}
function tick() { drawBig(); drawFootText(); drawTotal(); }   // ход записи в работе: события идут часто, поэтому меняются только числа
function renderRunning() { const it = snap && itemOf(snap.running); if (it && !lift && !turning) drawRow(it); tick(); renderRecJob(); }
function cheer(id) { const e = rows.get(id), s = e && e.querySelector(".s-state"); if (s && tabNow === "t-queue" && itemOf(id)?.state === "done") soykaUI.done(s); }

// ---------------------------------------------------------------- имя и люди в одну строку
// имя не помещается: выпадает середина. Между словами; не выходит – последнее слово целиком; и так не выходит – где придётся
const ink = document.createElement("canvas").getContext("2d");
function cutText(full, W, font) {
  ink.font = `${font.fontWeight} ${font.fontSize} ${font.fontFamily}`;   // font целиком браузер не отдаёт, когда есть font-variant и подобное
  ink.letterSpacing = font.letterSpacing === "normal" ? "0px" : font.letterSpacing;
  const fit = t => ink.measureText(t).width <= W - 1, starts = [0, ...[...full.matchAll(/[\s_]+(?=[^\s_])/g)].map(m => m.index + m[0].length)].filter((x, i, a) => !i || x !== a[i - 1]);
  const head = k => full.slice(0, starts[k]).replace(/[\s_,;:–—-]+$/, "") + "… ", tail = k => full.slice(starts[k]);
  let i = 1, k = starts.length - 1;
  if (k > 1 && fit(head(1) + tail(k))) {
    if (tail(k).length < 8 && k > 2 && fit(head(1) + tail(k - 1))) k--;   // «2.m4a» само по себе ничего не говорит: с ним и слово перед ним
    while (i + 1 < k && fit(head(i + 1) + tail(k))) i++;
    while (k - 1 > i && fit(head(i) + tail(k - 1))) k--;
    return [head(i), tail(k)];
  }
  for (const t of k > 0 ? [tail(k), full.slice(-9)] : [full.slice(-9)]) for (let c = full.length - t.length; c > 2; c--) if (fit(full.slice(0, c) + "…" + t)) return [full.slice(0, c).trimEnd() + "…", t];
  return [full.slice(0, -9), full.slice(-9)];
}
function cutName(e, full = e && e.dataset.name) {
  if (!e || full === undefined) return;
  const [a, b] = e.children;
  e.dataset.name = a.textContent = full; b.textContent = ""; delete e.dataset.tip;
  if (!e.clientWidth || a.scrollWidth <= a.clientWidth) return;
  [a.textContent, b.textContent] = cutText(full, e.clientWidth, getComputedStyle(e)); e.dataset.tip = full;
}
const slim = matchMedia("(max-width:1180px)");
function fitRow(e) {
  cutName(e.querySelector(".s-name")); fitPeople(e.querySelector(".about"));
  const how = e.querySelector(".how");
  if (how) slim.matches ? how.dataset.tip = how.dataset.say : delete how.dataset.tip;
}
function fitRows() {   // только строки у окна; остальные подгоняются, когда до них долистают
  if (tabNow === "t-queue") {
    const b = $("list").getBoundingClientRect();
    [...rows.values()].filter(e => { const r = e.getBoundingClientRect(); return r.height && r.bottom > b.top - 100 && r.top < b.bottom + 100; }).forEach(fitRow);
  }
  if (pl.id) cutName($("plName"));
}
$("queue").addEventListener("contentvisibilityautostatechange", e => { if (!e.skipped && e.target.matches(".s-row")) fitRow(e.target); });
function fitPeople(a) {   // плашки в один ряд; кто не поместился – под «+N», имена в подсказке
  if (!a || !a.clientWidth) return;
  const all = [...a.querySelectorAll(".s-person:not(.rest,.num)")], old = a.querySelector(".rest"), over = () => a.scrollWidth > a.clientWidth;
  if (old) old.remove();
  all.forEach(c => { c.hidden = false; c.style.flexShrink = 0; });
  if (!over()) return;
  const m = document.createElement("span"), gone = [];
  m.className = "s-person rest"; m.tabIndex = 0;
  const hide = () => { const c = all.pop(); c.hidden = true; gone.unshift(c.textContent); m.textContent = "+" + gone.length; m.dataset.tip = gone.join(", "); c.before(m); };
  while (all.length > 1 && over()) hide();
  if (!all[0]) return;
  all[0].style.flexShrink = 1;
  const name = all[0].querySelector("span");
  if (gone.length && name.clientWidth < 60 && name.scrollWidth > name.clientWidth) hide();   // от имени осталась бы буква
}
new ResizeObserver(() => { fitRows(); drawBig(); if (!$("none").hidden) drawHush(0); }).observe($("list"));
document.fonts.ready.then(fitRows);

// ---------------------------------------------------------------- кнопки строки
$("queue").addEventListener("click", e => {
  const b = e.target.closest("[data-do]"), it = b && itemOf(b.closest(".s-row").dataset.id);
  if (it && DO[b.dataset.do]) DO[b.dataset.do](it, b);
});
$("queue").addEventListener("dblclick", e => { const n = e.target.closest(".s-name"), it = n && itemOf(n.closest(".s-row").dataset.id); if (it && it.state !== "missing") rename(it); });
const FOLDER = {icon: "folder-open", text: T("Открыть папку"), id: "folder"}, BIN = {icon: "trash-2", danger: true};
const DO = {
  copy: (it, b) => COPY_DO.copy(b, it.id, b.dataset.tag),
  copies: (it, b) => COPY_DO.copies(b, it.id, b.dataset.tag),
  play: it => playItem(it),
  pen: it => rename(it),
  open: (it, b) => openReview(it, b.dataset.tag),
  folder: async (it, b) => toast(await api.open_folder(it.id, b.dataset.tag)),
  retry: async it => { await api.retry(it.id); refresh(); },
  fan: it => { opened.has(it.id) ? opened.delete(it.id) : opened.add(it.id); drawRow(it); },
  num: (it, b) => soykaUI.pop(b, [{text: T("Авто"), id: -1}, ...Array.from({length: 10}, (_, k) => ({text: String(k + 1), id: k + 1})).filter(o => o.id >= it.people.length)],
    {role: "listbox", value: it.clusters > 0 ? String(it.clusters) : T("Авто"), pick: async (t, o) => { toast(await api.set_clusters(it.id, o.id)); await refresh(); focusOn(it.id, "num"); }}),
  unperson: async (it, b) => { toast(await api.remove_person(it.id, b.dataset.name)); refresh(); },
  "rename-retry": (it) => { const name = (renameErr[it.id] || {}).name || it.pending_name; delete renameErr[it.id]; doRename(it, name); },
  "rename-cancel": async it => { delete renameErr[it.id]; await api.cancel_rename(it.id); refresh(); },
  ver: (it, b) => {
    const tag = b.dataset.tag, title = modelTitle(tag);
    soykaUI.pop(b, [FOLDER, "-", {...BIN, text: T("Удалить расшифровку"), id: "delete"}], {pick: async (t, o) => {
      if (o.id === "folder") return toast(await api.open_folder(it.id, tag));
      if (!await ask(T`Удалить расшифровку ${title}?`, T("Удалить"), T("Запись и расшифровки других моделей останутся"))) return;
      const err = await api.delete_result(it.id, tag);
      if (err) return toast(err, true);
      if ((it.versions || []).length < 3) opened.delete(it.id);
      refresh();
    }});
  },
  menu: (it, b) => {
    const s = it.state, all = it.versions || [], busy = s === "running";
    // у записи на паузе и с ошибкой прежние расшифровки открываются отсюда
    const old = s === "paused" ? all.filter(v => v.review).map(v => ({icon: "file-text", text: T`Открыть ${modelTitle(v.tag)}`, id: "open", tag: v.tag})) : [];
    soykaUI.pop(b, [FOLDER, ...old, ...(!busy && s !== "missing" && (all.length || s === "paused" || s === "error") ? [{icon: "rotate-ccw", text: T("Распознать заново"), id: "again"}] : []),
      ...(busy ? [] : ["-", {...BIN, text: T("Убрать из списка"), id: "remove"}])], {pick: async (t, o) => {
      if (o.id === "folder") toast(await api.open_folder(it.id));
      else if (o.id === "open") openReview(it, o.tag);
      else if (o.id === "again") { await api.restart(it.id); opened.delete(it.id); refresh(); }
      else takeOff(it);
    }});
  },
};
const focusOn = (id, what) => { const e = rows.get(id), b = e && (e.querySelector(`[data-do="${what}"]`) || e.querySelector("[data-do=menu]")); if (b) b.focus({preventScroll: true}); };

// ---------------------------------------------------------------- имя: правится на месте
function rename(it) {
  if (editing) return;
  editing = it.id; delete renameErr[it.id];
  const e = rows.get(it.id), [stem, ext] = split(it.name);
  e.querySelector(".title").innerHTML = `<div class="s-input"><input value="${esc(stem)}" aria-label="${T`Имя записи`}" maxlength="200" spellcheck="false" autocomplete="off"><span>${esc(ext)}</span></div>`;
  const f = e.querySelector(".title input");
  f.focus(); f.select();
  let over = false;
  const end = async (ok, back) => {
    if (over) return;
    over = true;
    const name = f.value.trim();
    if (ok && name && name !== stem) { f.disabled = true; await doRename(it, name); }
    editing = ""; e._html = "";
    const now = itemOf(it.id);
    if (now) drawRow(now);
    if (back) focusOn(it.id, "pen");
  };
  f.onkeydown = k => { if (k.key === "Enter" || k.key === "Escape") { k.preventDefault(); end(k.key === "Enter", true); } };
  f.onblur = () => end(true);
}
async function doRename(it, name) {
  const r = await api.rename(it.id, name);
  if (r.error) renameErr[it.id] = {msg: r.error, busy: r.busy, name};
  await refresh();
}

// ---------------------------------------------------------------- убрать из списка и вернуть: кнопкой в сообщении или Ctrl+Z, хоть несколько подряд
const off = [];
function takeOff(it) {
  const e = rows.get(it.id), beside = d => { let n = e; do n = n[d]; while (n && n._gone); return n; };
  const to = beside("nextElementSibling") || beside("previousElementSibling");
  e._gone = true; snap.items = snap.items.filter(x => x !== it);
  (to ? to.querySelector("[data-do=menu]") : document.querySelector("[data-pick]")).focus({preventScroll: true});
  if (pl.id === it.id) closePlayer();
  soykaUI.leave(e).then(ok => { if (ok && e._gone) { e.remove(); rows.delete(it.id); opened.delete(it.id); empty(); } });
  const x = {id: it.id, hush: soykaUI.toast(T("Запись убрана из списка"), {undo: () => putBack(x)})};
  off.push(x);
  x.out = api.remove(it.id).then(refresh);
}
async function putBack(x) {
  if (off.includes(x)) off.splice(off.indexOf(x), 1);
  x.hush(); await x.out;
  returning.add(x.id);
  const err = await api.restore(x.id);
  if (err) { returning.delete(x.id); return toast(err); }
  await refresh();
  const e = rows.get(x.id);
  if (e) { focusOn(x.id, "menu"); e.scrollIntoView({block: "nearest"}); }
}
document.addEventListener("keydown", e => {
  if (e.code !== "KeyZ" || !(e.ctrlKey || e.metaKey) || e.shiftKey || !off.length || tabNow !== "t-queue" || document.querySelector("dialog[open]") || e.target.matches("input,[contenteditable]")) return;
  e.preventDefault(); putBack(off.at(-1));
});

// ---------------------------------------------------------------- порядок: тянуть за ручку или стрелками на ней. Выше записи в работе не встать
const beside = (row, d) => { let e = row; do e = d < 0 ? e.previousElementSibling : e.nextElementSibling; while (e && e._gone); return e && e.dataset.id !== snap.running ? e : null; };
$("queue").addEventListener("pointerdown", e => {
  const g = e.target.closest(".grip");
  if (!g || e.button || editing) return;
  if (turning) return; if (landed) landed();
  e.preventDefault(); g.focus({preventScroll: true});
  const row = g.closest(".s-row"), v = soykaUI.track(); v.add(e);
  lift = {row, dy: e.clientY - row.getBoundingClientRect().top, y: e.clientY, v};
  row.classList.add("lift"); document.body.classList.add("holding"); carry();
});
// строка n уступает место row: доезжает с того места, где её видно
function hop(row, n, d) { const a = n.offsetTop + soykaUI.shiftOf(n); d < 0 ? n.before(row) : n.after(row); soykaUI.settle(n, a - n.offsetTop); }
function carry() {
  const {row, dy, y} = lift, top = () => $("queue").getBoundingClientRect().top, mid = () => y - dy - top() + row.offsetHeight / 2;
  for (const d of [-1, 1]) {
    for (let n = beside(row, d); n && (d < 0 ? mid() < n.offsetTop + n.offsetHeight / 2 : mid() > n.offsetTop + n.offsetHeight / 2); n = beside(row, d)) {
      hop(row, n, d);
    }
  }
  soykaUI.hold(row, lift.at = y - dy - top() - row.offsetTop);
}
addEventListener("pointermove", e => {
  if (!lift) return;
  if (!(e.buttons & 1)) return drop();
  lift.y = e.clientY; lift.v.add(e);
  const l = $("list"), r = l.getBoundingClientRect();
  if (e.clientY < r.top + 96) l.scrollTop -= 10; else if (e.clientY > r.bottom - 90) l.scrollTop += 10;
  carry();
});
function drop() {   // строка доезжает до места, порядок уходит в программу
  if (!lift) return;
  const {row, at, v} = lift;
  lift = null; document.body.classList.remove("holding"); row.classList.remove("lift");
  soykaUI.settle(row, at, v.get()[1]);   // летит на место с той скоростью, с какой отпустили
  row.style.zIndex = 4; setTimeout(() => { row.style.zIndex = ""; }, 400);
  focusOn(row.dataset.id, "grip");   // строка переезжала – фокус с неё слетел
  keepOrder(row.dataset.id);
}
addEventListener("keydown", e => {   // Esc – строка возвращается туда, откуда взяли
  if (!lift || e.key !== "Escape") return;
  e.preventDefault(); e.stopPropagation();
  const {row} = lift, was = snap.items.findIndex(x => x.id === row.dataset.id), a = row.offsetTop + lift.at;
  for (let k; (k = [...$("queue").children].filter(e => !e._gone).indexOf(row)) !== was;) { const d = was < k ? -1 : 1, n = beside(row, d); if (!n) break; hop(row, n, d); }
  lift.at = a - row.offsetTop; drop();
}, true);
async function keepOrder(id) {
  const order = [...$("queue").children].filter(e => !e._gone).map(e => e.dataset.id), to = order.indexOf(id);
  if (to === snap.items.findIndex(x => x.id === id)) return refresh();
  snap.items.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  await api.move(id, to); refresh();
}
addEventListener("pointerup", drop); addEventListener("pointercancel", drop); addEventListener("blur", drop);
$("queue").addEventListener("keydown", e => {
  if (!e.target.matches(".grip") || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
  e.preventDefault(); if (turning) return; if (landed) landed();
  const row = e.target.closest(".s-row"), d = e.key === "ArrowUp" ? -1 : 1, n = beside(row, d);
  if (!n) return;
  const a = row.offsetTop + soykaUI.shiftOf(row);
  hop(row, n, d); soykaUI.settle(row, a - row.offsetTop);
  e.target.focus({preventScroll: true}); row.scrollIntoView({block: "nearest"}); keepOrder(row.dataset.id);
});

// ---------------------------------------------------------------- новые записи: кнопкой или перетаскиванием (пути приходят в программу)
let waitAdd = 0;
function adding() { clearTimeout(waitAdd); waitAdd = setTimeout(() => toast(T("Добавляются записи…")), 1200); }   // большие файлы копируются в свою папку не сразу
document.querySelectorAll("[data-pick]").forEach(b => b.onclick = async () => { await api.pick_files(); refresh(); });   // что добавилось – событием queue
function arrive(list) {
  if (tabNow !== "t-queue") return;
  list[list.length - 1].scrollIntoView({block: "nearest"}); fitRows();
  list.forEach((e, k) => {
    if (returning.delete(e.dataset.id)) { e.hidden = true; soykaUI.back(e); return; }
    const n = Math.min(k, 12);
    soykaUI.move(e, {opacity: [0, 1], transform: ["translateY(24px)", "none"]}, {duration: 350, delay: n * 40, easing: soykaUI.ease("spring")});
    e.animate({backgroundColor: ["var(--accent-subtle)", "var(--accent-subtle)", "var(--surface1)"]}, {duration: 1600, delay: 200 + n * 40});
  });
}
function dropShow(n) {   // 0 – файлы унесли или отпустили
  if (n === over) return;
  if (n && tabNow !== "t-queue") showTab("t-queue");   // тащат над диктофоном – показать очередь
  const none = !$("queue").children.length, end = () => { if (!over) empty(); };
  over = n; if (n || !none) empty();
  if (swell) swell.stop();
  if (!soykaUI.springy()) { rise = n ? 1 : 0; return empty(); }
  swell = Motion.animate(rise, n ? 1 : 0, {...soykaUI.spring(n ? .45 : .3, n ? .25 : 0), onUpdate: v => { rise = Math.max(0, v); if (!over) drawHush(0); }, onComplete: end});
}
let dropT = 0;
const dropHide = () => dropShow(0), isFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files"), asked = () => document.querySelector("dialog[open]");
addEventListener("dragover", e => {
  if (!isFiles(e)) return;
  e.preventDefault();
  if (asked()) { e.dataTransfer.dropEffect = "none"; return; }
  const r = $("none").getBoundingClientRect(); if (r.width) aimX = (e.clientX - r.left) / r.width;
  e.dataTransfer.dropEffect = "copy"; dropShow(e.dataTransfer.items.length || 1);
  clearTimeout(dropT); dropT = setTimeout(dropHide, 900);   // пока файлы над окном, событие идёт постоянно; смолкло – их увели
}, true);   // до обработчика программы на document: он события дальше не пускает
addEventListener("dragleave", e => { if (!e.relatedTarget) dropHide(); }, true);
addEventListener("drop", e => {   // раньше обработчика программы: под открытым окном файлы не берутся
  if (!isFiles(e)) return;
  e.preventDefault(); dropHide();
  if (asked()) return e.stopImmediatePropagation();
  adding();
}, true);

// ---------------------------------------------------------------- кнопки под очередью: видны только те, что сейчас можно нажать
const firstTodo = () => snap.items.find(x => x.state === "queued" || x.state === "paused");
function footMode() {
  if (snap.busy) return snap.stopping ? "halt" : snap.user_paused ? "held" : "run" + (snap.stop_after ? "+" : "");
  if (dl.auto) return "auto";
  const next = firstTodo();
  return next ? `idle ${next.state} ${(snap.missing || []).length ? "get" : ""}` : "";
}
function drawFoot() {
  const f = $("foot"), mode = footMode(), btn = (act, icon, text, cls = " ghost", more = "") => `<button class="s-btn${cls}" data-foot="${act}"${more}>${I(icon)}${text}</button>`;
  if (f.dataset.k !== mode) {
    const had = f.contains(document.activeElement), [, next, get] = mode.split(" "), stop = btn("stop", "square", T("Стоп"), " ghost", ` data-tip="${T`Распознанное сохранится, продолжится с этого места`}"`);
    f.dataset.k = mode; f.hidden = !mode;
    f.innerHTML = (mode.startsWith("run") ? btn("hold", "pause", T("Пауза"), " ghost", ` data-tip="${T`Модель остаётся в памяти`}"`)
        + btn("last", snap.stop_after ? "check" : "skip-forward", T("Остановить после текущей"), " ghost", ` aria-pressed="${!!snap.stop_after}" data-tip="${T`Следующие записи не начнутся`}"`) + stop
      : mode === "held" ? btn("go-on", "play", T("Продолжить"), " primary") + stop
      : mode === "auto" ? btn("stop", "square", T("Стоп"))
      : mode.startsWith("idle") ? btn("go", get ? "download" : "play", (get ? T("Скачать и ") : "") + (next === "paused" ? (get ? T("продолжить") : T("Продолжить")) : get ? T("начать") : T("Начать")), " primary") : "")
      + `<span class="s-meta" role="status"></span>`;
    if (had) (f.querySelector("button") || document.body).focus();
  }
  drawFootText();
}
function leftText() {   // сколько осталось всей очереди: ждущие и остаток той, что в работе
  const it = itemOf(snap.running), sec = snap.eta_total + (it && it.eta ? it.eta * (1 - share(it)) : 0);
  return !it || !sec ? "" : sec < 60 ? T("Осталось меньше минуты") : T`Осталось около ${long(Math.ceil(sec / 60) * 60)}`;
}
function drawFootText() {
  const e = $("foot").querySelector(".s-meta");
  if (!e) return;
  const running = itemOf(snap.running);
  const text = snap.busy ? (snap.stopping ? T("Останавливается…") : snap.user_paused ? "" : snap.paused ? T("Очередь ждёт, пока идёт текст на ходу")
    : running ? leftText() : tr(statusText) || T("Модель загружается в память…")) : dl.auto ? T("Скачивается модель") : "";
  if (e.textContent !== text) e.textContent = text;
}
$("foot").onclick = async e => {
  const b = e.target.closest("[data-foot]"), act = b && b.dataset.foot;
  if (!act) return;
  if (act === "go") { fatalOff(); toast(await api.start(true)); }
  else if (act === "hold") await api.pause();
  else if (act === "go-on") toast(await api.resume());
  else if (act === "last") await api.stop_after(!snap.stop_after);
  else { await api.resume(); await api.stop_now(); }
  refresh();
};
