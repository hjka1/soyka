"use strict";
// Экран «Записи»: строки очереди, их порядок, новые файлы и кнопки под очередью. Данные – snap из app.js; строка живёт,
// пока запись в очереди, и перерисовывается, только если изменилась, – поэтому движение не обрывается, а фокус не теряется.
const rows = new Map();     // id записи -> её строка
const opened = new Set();   // у каких записей раскрыт список расшифровок
const renameErr = {};       // id -> {msg, busy, name}: ошибка переименования, пока её не закрыли
const returning = new Set();   // возвращаются «Вернуть»
let editing = "", lift = null, dropAt = null, drawn = false;
const itemOf = id => snap && snap.items.find(x => x.id === id);
const modelTitle = t => ((info && info.models.find(m => m.key === t)) || modelRows.find(r => r.key === t) || {}).title || t;

// ---------------------------------------------------------------- слова
const long = n => { n = Math.round(n); const h = n / 3600 | 0, m = Math.round(n % 3600 / 60); return n < 60 ? `${n} с` : m === 60 ? `${h + 1} ч 0 мин` : (h ? `${h} ч ` : "") + `${m} мин`; };
function whenText(sec) {   // «сегодня, 12:40», «вчера, 18:20», «12 декабря, 9:15»
  const d = new Date(sec * 1000), now = new Date(), was = new Date(); was.setDate(now.getDate() - 1);
  const time = d.toLocaleTimeString("ru", {hour: "numeric", minute: "2-digit"});
  const day = iso(d) === iso(now) ? "сегодня" : iso(d) === iso(was) ? "вчера"
    : d.toLocaleDateString("ru", {day: "numeric", month: "long", ...(d.getFullYear() === now.getFullYear() ? {} : {year: "numeric"})}).replace(/\sг\.$/, "");
  return `${day}, ${time}`;
}
// сколько записи в работе уже сделано, 0–1: этапы – по тому, сколько обычно занимают; назад не идёт
const WEIGHT = {"Подготовка аудио": 3, "Распознавание": 60, "Разметка голосов": 25, "Уточнение голосов": 12};   // названия – pipeline.py, speakers.py
function share(it) {
  const l = live[it.id];
  if (!l) return 0;
  const w = l.stages.map(x => WEIGHT[x] || 10), all = w.reduce((s, x) => s + x, 0);
  if (all) l.top = Math.max(l.top, Math.min(1, (w.slice(0, l.index).reduce((s, x) => s + x, 0) + (w[l.index] || 0) * Math.min(l.frac, 1)) / all));
  return l.top;
}

// ---------------------------------------------------------------- строка
const state = (cls, icon, text) => `<span class="s-state ${cls}">${icon}<span>${text}</span></span>`;
function stateHtml(it) {
  const s = it.state, l = live[it.id];
  if (s === "running") return snap.stopping ? state("warn", I("loader-circle", "s-spin"), "Останавливаю…")
    : snap.paused ? state("warn", I("pause"), "На паузе")
    : l && l.stages.length ? `<span class="s-state run">${I("loader-circle", "s-spin")}<span data-run></span></span>` : state("run", I("loader-circle", "s-spin"), "Запуск…");
  if (s === "paused") return state("warn", I("pause"), "На паузе");
  if (s === "missing") return state("warn", I("triangle-alert"), "Нет файла");
  if (s === "error") return state("err", I("circle-x"), "Ошибка");
  if (s === "done") return state("ok", I("circle-check"), "Готово");
  if (s === "unknown") return state("warn", I("triangle-alert"), "Ошибка настроек");
  return state("", I("clock"), "В очереди");
}
// у кого есть имя – цвет свой, без имени – серая точка
function chip(name, more = "") {
  const k = voices.findIndex(v => v.name === name);
  return `<span class="s-person" style="--v:var(${k < 0 ? "--text4" : "--v" + k % 8})"><i></i><span>${esc(name)}${more}</span></span>`;
}
// готовая – кто говорит в расшифровке; ждущая – сколько участников (меняется здесь же) и кого отметили в диктофоне
function crowd(it) {
  if (it.state === "done") return (it.found || []).map(n => chip(n)).join("") + (it.lost || []).map(n => chip(n, " · не найден")).join("");
  if (it.state === "missing" || it.state === "unknown" || !it.uses_speakers) return "";
  const n = it.clusters > 0 ? it.clusters : 0, can = !it.people_block;
  return (can ? `<button class="s-person num" data-do="num" data-tip="Участников" aria-haspopup="listbox" aria-expanded="false" aria-label="Участников: ${n || "авто"}">${I("users")}${n || "Авто"}</button>`
    : n ? `<span class="s-person num" data-tip="Участников">${I("users")}${n}</span>` : "")
    + it.people.map(p => can ? chip(p).replace(/<\/span>$/, `<button data-do="unperson" data-name="${esc(p)}" data-tip="Убрать" aria-label="Убрать: ${esc(p)}">${I("x")}</button></span>`) : chip(p)).join("");
}
const openBtn = (it, v, ghost) => v.review ? `<button class="s-btn sm${ghost ? " ghost" : ""}" data-do="open" data-tag="${esc(v.tag)}">Открыть</button>`
  : `<button class="s-btn sm${ghost ? " ghost" : ""}" data-do="folder" data-tag="${esc(v.tag)}" data-tip="Распознана без спикеров: править нечего, текст – в папке">Папка</button>`;
function rowHtml(it) {
  const s = it.state, all = it.versions || [], work = s === "running" || s === "paused", done = s === "done";
  const top = done ? all.find(v => v.tag === it.result) || all[0] : null, rest = work ? [] : all.filter(v => v !== top);   // top – какую расшифровку открывает «Открыть»
  const by = top && (all.length > 1 || top.tag !== snap.model_key) ? `<div class="by"><span data-full>${esc(modelTitle(top.tag))}</span></div>` : "";
  const fan = rest.length ? `<button class="fan" data-do="fan" data-n="${Math.min(rest.length, 2)}" aria-expanded="false" data-tip="Есть и в ${esc(rest.map(v => modelTitle(v.tag)).join(", "))}" aria-label="Другие расшифровки"><i></i><i></i><i>${I("chevron-down")}</i></button>` : "";
  const vers = rest.length ? `<ul class="vers">${all.map((v, k) => `<li style="--i:${k}"><b>${esc(modelTitle(v.tag))}${v.tag === snap.model_key ? '<span class="s-tag">выбрана</span>' : ""}</b><span class="s-meta">${whenText(v.when)}</span><span class="s-row-end">${openBtn(it, v, true)}<button class="s-btn ghost icon sm" data-do="ver" data-tag="${esc(v.tag)}" data-tip="Ещё" aria-label="Ещё, ${esc(modelTitle(v.tag))}">${I("ellipsis")}</button></span></li>`).join("")}</ul>` : "";
  const inside = work ? `<div class="s-bar ${s === "paused" || snap.paused || snap.stopping ? "warn" : "live"}"><i data-bar></i></div>` : vers;
  return `<div class="s-row-main">${s === "running" ? "<span></span>" : `<button class="grip" data-do="grip" aria-label="Порядок: ${esc(it.name)}, стрелки вверх и вниз">${I("grip-vertical")}</button>`}`
    + `<button class="s-btn ghost icon sm row-play" data-do="play"${s === "missing" ? " disabled" : ""} aria-label="Слушать ${esc(it.name)}">${I("play")}</button>`
    + `<div style="min-width:0"><div class="title"><div class="s-name" data-name="${esc(it.name)}"><span>${esc(it.name)}</span><span></span></div>${s === "missing" ? "" : `<button class="pen" data-do="pen" data-tip="Переименовать" aria-label="Переименовать ${esc(it.name)}">${I("pencil")}</button>`}</div>`
    + `<div class="about">${it.duration ? `<span class="s-meta">${long(it.duration)}</span>` : ""}${crowd(it)}</div></div>`
    + `<div style="min-width:0">${stateHtml(it)}${by}</div><div>${fan}</div>`
    + `<div class="s-row-end">${top ? openBtn(it, top) : ""}<button class="s-btn ghost icon sm" data-do="menu" data-tip="Ещё" aria-label="Ещё">${I("ellipsis")}</button></div></div>`
    + notes(it) + (inside ? `<div class="s-more"><div><div class="s-more-in">${inside}</div></div></div>` : "");
}
function notes(it) {   // под строкой: почему не распознана и что с именем
  const err = renameErr[it.id] || (it.rename_error ? {msg: it.rename_error, busy: !!it.pending_name} : null), btn = (act, text) => `<button class="s-btn sm" data-do="${act}">${text}</button>`;
  return (it.state === "error" ? `<div class="say-row err"><span>${esc(it.error)}</span>${btn("retry", "Повторить")}</div>` : "")
    + (it.pending_name && !it.rename_error && !renameErr[it.id] ? `<div class="say-row"><span>Станет «${esc(it.pending_name)}», когда распознавание закончится или остановится</span>${btn("rename-cancel", "Оставить как было")}</div>` : "")
    + (err ? `<div class="say-row err"><span>${esc(err.msg)}</span>${err.busy ? btn("rename-retry", "Повторить") : ""}${btn("rename-cancel", "Оставить как было")}</div>` : "");
}
function drawRow(it) {
  let e = rows.get(it.id);
  const fresh = !e;
  if (fresh) { e = document.createElement("div"); e.className = "s-row"; e.dataset.id = it.id; rows.set(it.id, e); }
  if (editing === it.id) return e;   // пока имя правят, строку не трогать
  const html = rowHtml(it);
  if (e._html !== html) {
    const at = !fresh && e.contains(document.activeElement) ? document.activeElement.dataset : null;
    e.innerHTML = html; e._html = html;
    const p = e.querySelector("[data-do=play]"); markPlay(p, it.id === pl.id, true);
    if (at && at.do) { const b = e.querySelector(`[data-do="${at.do}"]${at.tag ? `[data-tag="${CSS.escape(at.tag)}"]` : ""}`) || e.querySelector("[data-do=menu]"); b.focus({preventScroll: true}); }
    if (!fresh) { e.offsetHeight; fitRow(e); }   // раскрытие полосы – переходом: сначала свёрнутая
  }
  const b = e.querySelector("[data-bar]"), fan = e.querySelector(".fan"), on = !!b || (!!fan && opened.has(it.id));
  if (b) b.style.transform = `scaleX(${it.state === "running" ? share(it) : it.total ? it.pos / it.total : 0})`;
  e.classList.toggle("open", on);
  if (fan) fan.setAttribute("aria-expanded", String(on));
  return e;
}
function drawQueue() {
  if (lift) return;   // строку несут – список дорисуется, когда отпустят
  const box = $("queue"), fresh = [], ids = new Set(snap.items.map(x => x.id));
  for (const [id, e] of rows) if (!ids.has(id) && !e._gone) { e.remove(); rows.delete(id); opened.delete(id); }
  let prev = null;
  for (const it of snap.items) {
    const add = !rows.has(it.id), e = drawRow(it);
    if (e._gone) { e._gone = false; returning.delete(it.id); saysoUI.back(e); }
    let next = prev ? prev.nextElementSibling : box.firstElementChild;
    while (next && next !== e && next._gone) next = next.nextElementSibling;
    if (next !== e) prev ? prev.after(e) : box.prepend(e);
    if (add) fresh.push(e);
    prev = e;
  }
  empty(); fitRows();
  if (fresh.length && drawn) arrive(fresh);
  drawn = true;
  tick();
}
function empty() { const no = !$("queue").children.length; $("queue").hidden = no; $("none").hidden = !no; }
function tick() {   // ход записи в работе: события идут часто, поэтому меняются только числа
  const it = snap && itemOf(snap.running), e = it && rows.get(it.id);
  if (e) {
    const t = e.querySelector("[data-run]"), b = e.querySelector("[data-bar]"), s = share(it);
    if (t) t.textContent = `Распознаётся, ${Math.min(99, Math.round(s * 100))} %`;
    if (b) b.style.transform = `scaleX(${s})`;
  }
  drawFootText(); drawTotal();
}
function renderRunning() { const it = snap && itemOf(snap.running); if (it && !lift) drawRow(it); tick(); renderRecJob(); }
function cheer(id) { const e = rows.get(id), s = e && e.querySelector(".s-state"); if (s && tabNow === "t-queue" && itemOf(id)?.state === "done") saysoUI.done(s); }

// ---------------------------------------------------------------- имя и люди в одну строку
// имя не помещается: выпадает середина. Между словами; не выходит – последнее слово целиком; и так не выходит – где придётся
const ink = document.createElement("canvas").getContext("2d");
function cutText(full, W, font) {
  ink.font = font;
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
  [a.textContent, b.textContent] = cutText(full, e.clientWidth, getComputedStyle(e).font); e.dataset.tip = full;
}
function fitRow(e) { cutName(e.querySelector(".s-name")); fitPeople(e.querySelector(".about")); }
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
  while (all.length > 1 && over()) { const c = all.pop(); c.hidden = true; gone.unshift(c.textContent); m.textContent = "+" + gone.length; m.dataset.tip = gone.join(", "); a.append(m); }
  if (all[0]) all[0].style.flexShrink = 1;
}
new ResizeObserver(fitRows).observe($("list"));
document.fonts.ready.then(fitRows);

// ---------------------------------------------------------------- кнопки строки
$("queue").addEventListener("click", e => {
  const b = e.target.closest("[data-do]"), it = b && itemOf(b.closest(".s-row").dataset.id);
  if (it && DO[b.dataset.do]) DO[b.dataset.do](it, b);
});
$("queue").addEventListener("dblclick", e => { const n = e.target.closest(".s-name"), it = n && itemOf(n.closest(".s-row").dataset.id); if (it && it.state !== "missing") rename(it); });
const FOLDER = {icon: "folder-open", text: "Открыть папку", id: "folder"}, BIN = {icon: "trash-2", danger: true};
const DO = {
  play: it => playItem(it),
  pen: it => rename(it),
  open: (it, b) => openReview(it, b.dataset.tag),
  folder: async (it, b) => toast(await api.open_folder(it.id, b.dataset.tag)),
  retry: async it => { await api.retry(it.id); refresh(); },
  fan: it => { opened.has(it.id) ? opened.delete(it.id) : opened.add(it.id); drawRow(it); },
  num: (it, b) => saysoUI.pop(b, [{text: "Авто", id: -1}, ...Array.from({length: 10}, (_, k) => ({text: String(k + 1), id: k + 1})).filter(o => o.id >= it.people.length)],
    {role: "listbox", value: it.clusters > 0 ? String(it.clusters) : "Авто", pick: async (t, o) => { toast(await api.set_clusters(it.id, o.id)); await refresh(); focusOn(it.id, "num"); }}),
  unperson: async (it, b) => { toast(await api.remove_person(it.id, b.dataset.name)); refresh(); },
  "rename-retry": (it) => { const name = (renameErr[it.id] || {}).name || it.pending_name; delete renameErr[it.id]; doRename(it, name); },
  "rename-cancel": async it => { delete renameErr[it.id]; await api.cancel_rename(it.id); refresh(); },
  ver: (it, b) => {
    const tag = b.dataset.tag, title = modelTitle(tag);
    saysoUI.pop(b, [FOLDER, "-", {...BIN, text: "Удалить расшифровку", id: "delete"}], {pick: async (t, o) => {
      if (o.id === "folder") return toast(await api.open_folder(it.id, tag));
      if (!await ask(`Удалить расшифровку ${title}?`, "Удалить", "Запись и расшифровки других моделей останутся.")) return;
      const err = await api.delete_result(it.id, tag);
      if (err) return toast(err, true);
      if ((it.versions || []).length < 3) opened.delete(it.id);
      refresh();
    }});
  },
  menu: (it, b) => {
    const s = it.state, all = it.versions || [], busy = s === "running";
    // у записи на паузе и с ошибкой прежние расшифровки открываются отсюда
    const old = s === "paused" ? all.filter(v => v.review).map(v => ({icon: "file-text", text: `Открыть ${modelTitle(v.tag)}`, id: "open", tag: v.tag})) : [];
    saysoUI.pop(b, [FOLDER, ...old, ...(!busy && s !== "missing" && (all.length || s === "paused" || s === "error") ? [{icon: "rotate-ccw", text: "Распознать заново", id: "again"}] : []),
      ...(busy ? [] : ["-", {...BIN, text: "Убрать из списка", id: "remove"}])], {pick: async (t, o) => {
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
  e.querySelector(".title").innerHTML = `<div class="s-input"><input value="${esc(stem)}" aria-label="Имя записи" maxlength="200" spellcheck="false" autocomplete="off"><span>${esc(ext)}</span></div>`;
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
  saysoUI.leave(e).then(ok => { if (ok && e._gone) { e.remove(); rows.delete(it.id); opened.delete(it.id); empty(); } });
  const x = {id: it.id, hush: saysoUI.toast("Запись убрана из списка", {undo: () => putBack(x)})};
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
  e.preventDefault(); g.focus({preventScroll: true});
  const row = g.closest(".s-row");
  lift = {row, dy: e.clientY - row.getBoundingClientRect().top, y: e.clientY};
  row.classList.add("lift"); document.body.classList.add("holding"); carry();
});
function carry() {
  const {row, dy, y} = lift, top = () => $("queue").getBoundingClientRect().top, mid = () => y - dy - top() + row.offsetHeight / 2;
  for (const d of [-1, 1]) {
    for (let n = beside(row, d); n && (d < 0 ? mid() < n.offsetTop + n.offsetHeight / 2 : mid() > n.offsetTop + n.offsetHeight / 2); n = beside(row, d)) {
      const a = n.getBoundingClientRect().top;
      d < 0 ? n.before(row) : n.after(row);
      n.getAnimations().forEach(x => x.cancel());
      saysoUI.move(n, {transform: [`translateY(${a - n.getBoundingClientRect().top}px)`, "none"]}, {duration: 350, easing: saysoUI.ease("spring")});
    }
  }
  row.style.transform = `translateY(${y - dy - top() - row.offsetTop}px)`;
}
addEventListener("pointermove", e => {
  if (!lift) return;
  if (!(e.buttons & 1)) return drop();
  lift.y = e.clientY;
  const l = $("list"), r = l.getBoundingClientRect();
  if (e.clientY < r.top + 32) l.scrollTop -= 10; else if (e.clientY > r.bottom - 32) l.scrollTop += 10;
  carry();
});
function drop() {   // строка доезжает до места, порядок уходит в программу
  if (!lift) return;
  const {row} = lift, from = row.getBoundingClientRect().top;
  lift = null; document.body.classList.remove("holding"); row.classList.remove("lift"); row.style.transform = "";
  const d = from - row.getBoundingClientRect().top;
  if (d) saysoUI.move(row, {transform: [`translateY(${d}px)`, "none"]}, {duration: 350, easing: saysoUI.ease("spring")});
  focusOn(row.dataset.id, "grip");   // строка переезжала – фокус с неё слетел
  settle(row.dataset.id);
}
async function settle(id) {
  const order = [...$("queue").children].filter(e => !e._gone).map(e => e.dataset.id), to = order.indexOf(id);
  if (to === snap.items.findIndex(x => x.id === id)) return refresh();
  snap.items.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  await api.move(id, to); refresh();
}
addEventListener("pointerup", drop); addEventListener("pointercancel", drop); addEventListener("blur", drop);
$("queue").addEventListener("keydown", e => {
  if (!e.target.matches(".grip") || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
  e.preventDefault();
  const row = e.target.closest(".s-row"), d = e.key === "ArrowUp" ? -1 : 1, n = beside(row, d);
  if (!n) return;
  saysoUI.flip($("queue"), () => d < 0 ? n.before(row) : n.after(row));
  e.target.focus({preventScroll: true}); row.scrollIntoView({block: "nearest"}); settle(row.dataset.id);
});

// ---------------------------------------------------------------- новые записи: кнопкой или перетаскиванием (пути приходят в Python: app.py, _on_drop)
let waitAdd = 0;
function adding() { clearTimeout(waitAdd); waitAdd = setTimeout(() => toast("Добавляю записи…"), 1200); }   // большие файлы копируются в свою папку не сразу
document.querySelectorAll("[data-pick]").forEach(b => b.onclick = async () => { await api.pick_files(); refresh(); });   // что добавилось – событием queue
function arrive(list) {
  const at = dropAt && performance.now() - dropAt.t < 20000 ? dropAt : null;
  dropAt = null;
  if (tabNow !== "t-queue") return;
  list[list.length - 1].scrollIntoView({block: "nearest"}); fitRows();
  list.forEach((e, k) => {
    if (returning.delete(e.dataset.id)) { e.hidden = true; saysoUI.back(e); return; }
    const to = e.getBoundingClientRect(), n = Math.min(k, 12);
    if (at && k < 6) fly(at.x, at.y, to, k);
    saysoUI.move(e, {opacity: [0, 1], transform: ["translateY(-10px)", "none"]}, {duration: 350, delay: at ? 260 + n * 60 : n * 50, easing: saysoUI.ease("spring")});
    e.animate({backgroundColor: ["var(--accent-subtle)", "var(--accent-subtle)", "transparent"]}, {duration: 1600, delay: 260 + n * 60});
  });
}
function fly(x, y, to, k) {   // лист летит от указателя на своё место в очереди
  if (calmNow()) return;
  const e = document.createElement("div");
  e.className = "fly sheet-f"; e.innerHTML = I("file-audio"); document.body.append(e);
  saysoUI.move(e, {transform: [`translate(${x - 26}px,${y - 32}px)`, `translate(${to.left + 46}px,${Math.min(to.top, innerHeight - 80) - 2}px) scale(.3)`], opacity: [1, 1, 0]},
    {duration: 420, delay: k * 60, easing: saysoUI.ease("ease-out")}).finished.finally(() => e.remove());
}
function dropShow(n) {
  const d = $("drop"), k = Math.max(1, Math.min(3, n));
  if (d.classList.contains("on")) return;
  if (tabNow !== "t-queue") showTab("t-queue");   // тащат над диктофоном – показать очередь
  d.querySelector(".deal").innerHTML = `<div class="sheet-f">${I("file-audio")}</div>`.repeat(k);
  d.querySelector("b").textContent = n > 1 ? `Отпустите, чтобы добавить ${n} ${plural(n, "файл", "файла", "файлов")}` : "Отпустите, чтобы добавить";
  d.dataset.n = k; d.offsetWidth; d.classList.add("on");
}
let dropT = 0;
const dropHide = () => $("drop").classList.remove("on"), isFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files"), asked = () => document.querySelector("dialog[open]");
addEventListener("dragover", e => {
  if (!isFiles(e)) return;
  e.preventDefault();
  if (asked()) { e.dataTransfer.dropEffect = "none"; return; }
  e.dataTransfer.dropEffect = "copy"; dropShow(e.dataTransfer.items.length);
  clearTimeout(dropT); dropT = setTimeout(dropHide, 900);   // пока файлы над окном, событие идёт постоянно; смолкло – их увели
}, true);   // до обработчика программы на document: он события дальше не пускает
addEventListener("dragleave", e => { if (!e.relatedTarget) dropHide(); }, true);
addEventListener("drop", e => {   // раньше обработчика программы: под открытым окном файлы не берутся
  if (!isFiles(e)) return;
  e.preventDefault(); dropHide();
  if (asked()) return e.stopImmediatePropagation();
  dropAt = {x: e.clientX, y: e.clientY, t: performance.now()}; adding();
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
  const f = $("foot"), mode = footMode(), btn = (act, icon, text, cls = "", more = "") => `<button class="s-btn${cls}" data-foot="${act}"${more}>${I(icon)}${text}</button>`;
  if (f.dataset.k !== mode) {
    const had = f.contains(document.activeElement), [, next, get] = mode.split(" "), stop = btn("stop", "square", "Стоп", "", ` data-tip="Распознанное сохранится, продолжится с этого места"`);
    f.dataset.k = mode; f.hidden = !mode;
    f.innerHTML = (mode.startsWith("run") ? btn("hold", "pause", "Пауза", "", ` data-tip="Модель остаётся в памяти"`)
        + btn("last", snap.stop_after ? "check" : "skip-forward", "Остановить после текущей", "", ` aria-pressed="${!!snap.stop_after}" data-tip="Следующие записи не начнутся"`) + stop
      : mode === "held" ? btn("go-on", "play", "Продолжить", " primary") + stop
      : mode === "auto" ? btn("stop", "square", "Стоп")
      : mode.startsWith("idle") ? btn("go", get ? "download" : "play", (get ? "Скачать и " : "") + (next === "paused" ? (get ? "продолжить" : "Продолжить") : get ? "начать" : "Начать"), " primary") : "")
      + `<span class="s-meta" role="status"></span>`;
    if (had) (f.querySelector("button") || document.body).focus();
  }
  drawFootText();
}
function leftText() {   // сколько осталось всей очереди: ждущие и остаток той, что в работе
  const it = itemOf(snap.running), sec = snap.eta_total + (it && it.eta ? it.eta * (1 - share(it)) : 0);
  return !it || !sec ? "" : sec < 60 ? "Осталось меньше минуты" : `Осталось около ${long(Math.ceil(sec / 60) * 60)}`;
}
function drawFootText() {
  const e = $("foot").querySelector(".s-meta");
  if (!e) return;
  const running = itemOf(snap.running);
  const text = snap.busy ? (snap.stopping ? "Останавливаю…" : snap.user_paused ? "" : snap.paused ? "Очередь ждёт, пока идёт текст на ходу"
    : running ? leftText() : statusText || "Загружаю модель в память…") : dl.auto ? "Скачивается модель" : "";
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
