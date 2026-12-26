"use strict";
// Редактор расшифровки во вкладке «Правки» окна программы (app.js). Реплики рисует в root, карточки участников –
// в side (правая колонка); звук, черновик и сохранение – у хозяина (host):
//   host.draft          – черновик прошлых правок {…данные, edits, when} или null
//   host.saveDraft(d)   – сохранить черновик (d = null – убрать)
//   host.play(a, b)     – проиграть запись с a по b секунд; host.pause(); host.playing() – играет ли эта запись
//   host.onTime(cb)     – cb(секунда | null) по ходу звука: подсветить реплику и слово
//   host.status(text)   – строка состояния
//   host.changed()      – поменялось то, от чего зависят кнопки над текстом (отмена, «Применить», лента в плеере)
//   host.people()       – имена сохранённых голосов: подсказки при переименовании
// Текст реплики правится как обычный текст; при выходе из него новый текст сопоставляется со старыми словами
// (align): у неизменённых слов время прежнее, новым – на месте заменённых или между соседями.
// Каждое действие – шаг отмены (Ctrl+Z / Ctrl+Y). Реплики не меняются на месте, а заменяются новыми
// (у новой тот же id, если это та же реплика): шаг отмены – копия списка реплик (ссылки) и говорящих.
// Строка на экране живёт, пока жива реплика с её id: меняются только её части, ушедшие уезжают, новые выезжают.
// Строки лежат пачками по 10 (.bunch): за краем окна браузер не рисует пачку целиком – так быстрее, чем следить за каждой.
window.SoykaReview = (() => {
  const UNDO = 200;   // шагов отмены
  const I = (...a) => soykaUI.icon(...a);
  const h = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const clone = o => JSON.parse(JSON.stringify(o));
  const clockOf = n => { n = Math.floor(Math.max(0, n || 0)); const hh = n / 3600 | 0, m = (n / 60 | 0) % 60, s = String(n % 60).padStart(2, "0"); return hh ? `${hh}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`; };
  const tokens = s => s.split(/\s+/).filter(Boolean);
  const shown = tr => tr.words.map(w => w.w.trim()).join(" ");   // текст реплики, как он виден: слова через пробел
  const norm = s => s.replace(/\s+/g, " ").trim();
  const calm = () => document.documentElement.dataset.motion === "less";
  let uid = 0;   // id реплик: только в окне, в черновик и в файл правок не попадают

  // Enter: где разрезать текст, если курсор на символе c -> [до, после]. Слово пополам не режется: курсор внутри слова –
  // после него, внутри последнего – перед ним. Слипшиеся («вот...Не») – там, где стоит курсор
  function cutAt(text, c) {
    let a = text.slice(0, c), b = text.slice(c);
    if (/\S$/.test(a) && /^\S/.test(b) && !(/[.!?…,;:)»]$/.test(a) && /^[\p{L}«(]/u.test(b))) {
      const rest = b.match(/^\S+/)[0], head = a.match(/\S+$/)[0];
      if (b.slice(rest.length).trim()) { a += rest; b = b.slice(rest.length); }
      else { b = head + b; a = a.slice(0, -head.length); }
    }
    return [a, b];
  }

  // слова реплики + её новый текст -> новые слова. from/to – где можно поставить слова, если старых нет
  // (конец предыдущего слова и начало следующего). Совпавшие слова – те же объекты.
  function align(old, txt, from = 0, to = from) {
    const a = old.map(w => w.w.trim()), b = tokens(txt), n = a.length, m = b.length;
    const L = Array.from({length: n + 1}, () => new Int32Array(m + 1));   // общая часть с конца
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    const out = [];
    let i = 0, j = 0, ri = 0, rj = 0;   // начало несовпавшего куска
    const flush = () => {   // старые ri..i заменены новыми rj..j
      const k = j - rj;
      if (!k) return;
      let s, e;
      if (i > ri) { s = old[ri].s; e = old[i - 1].e; }
      else { s = out.length ? out[out.length - 1].e : from; e = i < n ? old[i].s : Math.max(to, s); }
      if (e < s) e = s;
      const step = (e - s) / k;
      // у набранного человеком нет sure: false – «говорящий определён неуверенно»; в окне это не показывается, остаётся в файле
      for (let q = 0; q < k; q++) out.push({w: " " + b[rj + q], s: +(s + step * q).toFixed(3), e: +(s + step * (q + 1)).toFixed(3)});
    };
    while (i < n || j < m) {
      if (i < n && j < m && a[i] === b[j]) { flush(); out.push(old[i]); i++; j++; ri = i; rj = j; }
      else if (j < m && (i >= n || L[i][j + 1] >= L[i + 1][j])) j++;
      else i++;
    }
    flush();
    return out;
  }

  // ---------- окно «Найти и заменить»: одно на программу, работает с редактором, который его открыл
  const HIST = {q: [], r: []};   // последние запросы, пока программа открыта
  const HL = typeof Highlight === "function" && window.CSS && CSS.highlights;   // подсветка без правки текста
  const reEsc = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const F = id => document.getElementById(id), fnd = typeof document !== "undefined" ? F("find") : null;   // без документа (проверка align в node) окна нет
  let finder = null;   // поиск редактора, который его открыл
  if (fnd) {
    fnd.addEventListener("click", e => { const b = e.target.closest("[data-f]"); if (b && finder) finder[b.dataset.f](); });
    fnd.addEventListener("input", e => { if (finder && e.target.id !== "fR") finder.reset(); });
    fnd.addEventListener("change", e => { if (finder && e.target.matches("#fW,#fC")) finder.reset(); });
    fnd.addEventListener("focusin", () => finder && finder.run());   // текст могли поправить
    fnd.addEventListener("keydown", e => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); if (finder) finder.close(); }
      else if (e.key === "Enter" && e.target.matches("#fQ,#fR") && finder) { e.preventDefault(); e.stopPropagation(); finder.go(e.shiftKey ? -1 : 1); }
    });
    fnd.querySelector("header").addEventListener("pointerdown", e => {   // окно – за заголовок, куда удобно
      if (e.button || e.target.closest("button")) return;
      e.preventDefault();
      const r = fnd.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
      const go = m => { fnd.style.left = Math.max(0, Math.min(innerWidth - r.width, m.clientX - dx)) + "px"; fnd.style.top = Math.max(0, Math.min(innerHeight - 48, m.clientY - dy)) + "px"; fnd.style.right = "auto"; };
      const off = () => { removeEventListener("pointermove", go); removeEventListener("pointerup", off); };
      addEventListener("pointermove", go); addEventListener("pointerup", off);
    });
  }

  function create(root, side, base, host) {
    let data, edits = 0, undo = [], redo = [], applied = "", before = "", sent = "", dirty = false;
    let picked = new Set(), anchor = 0, heardId = 0, lastFlag = 0, nameEdit = -1, hold = null, quiet = false, saw = 0, spotAt = 0, alive = true;
    const rows = new Map(), cards = [];
    root.classList.add("rv-ed");
    const onScreen = () => !root.hidden && !root.closest(".pane[hidden]");
    root.innerHTML = `<div class="s-note rv-note" hidden>${I("info")}<p></p><button class="s-btn ghost icon sm" data-tip="${T`Закрыть`}" aria-label="${T`Закрыть`}">${I("x")}</button></div>`
      + `<div class="turns s-scroll"></div><div class="bulk lens" data-lens="7 90 24" hidden></div>`;
    const note = root.querySelector(".rv-note"), box = root.querySelector(".turns"), bulk = root.querySelector(".bulk");
    glass.watch(bulk);
    side.classList.add("voices");
    note.querySelector("button").onclick = () => { note.hidden = true; };

    const at = id => data.turns.findIndex(t => t.id === id);
    const sig = () => JSON.stringify([data.turns.map(t => [t.spk, t.start, t.note || "", shown(t)]), data.speakers.map(s => s.name)]);
    const bare = () => ({...data, turns: data.turns.map(({id, ...t}) => t), speakers: data.speakers.map(({id, ...s}) => s)});
    function load() {
      const d = host.draft;
      const strip = x => {   // интонацию больше не считают: её поля из расшифровок прежних версий – не тащить в правки
        x.turns = x.turns.map(({contour, contour_fix, slope, end_semi, semi, loud_z, pauses, id, ...tr}) => ({...tr, id: ++uid}));
        x.speakers = x.speakers.map(({f0, id, ...sp}) => ({...sp, id: ++uid}));
        return x;
      };
      data = strip(clone(base)); applied = sig();
      if (d && d.turns && d.speakers) {
        edits = d.edits || 0;
        data = strip(clone(d)); delete data.edits; delete data.when;
        note.querySelector("p").textContent = T`Подхвачен черновик правок${d.when ? T(" от ") + d.when : ""}. «Сбросить правки» вернёт исходную расшифровку`;
        note.hidden = false;
      } else { edits = 0; note.hidden = true; }
      before = applied; dirty = sig() !== applied;
      undo = []; redo = []; picked.clear(); anchor = 0; heardId = 0; lastFlag = 0;
    }
    function persist() {
      edits++;
      dirty = sig() !== applied;
      host.saveDraft({...bare(), edits, when: new Date().toLocaleString(LOCALE)});
      host.status(T`правок: ${edits}`);
    }

    // ---------- изменения: каждое – шаг отмены
    const snap = () => ({turns: data.turns.slice(), speakers: data.speakers.map(s => ({...s}))});
    function change(fn, after) {   // fn меняет data (реплики – заменой) и -> была ли правка; after – что сделать потом
      const was = snap();
      if (!fn()) return false;
      undo.push(was); if (undo.length > UNDO) undo.shift();
      redo = [];
      persist(); sync(); if (after) after();
      return true;
    }
    function step(from, to) {
      if (!from.length) return;
      to.push(snap());
      const s = from.pop();
      data.turns = s.turns; data.speakers = s.speakers;
      persist(); sync();
    }
    const upd = (i, patch) => { data.turns[i] = {...data.turns[i], ...patch}; };

    function setText(i, txt) {   // новый текст реплики i; пустой – реплики нет. -> была ли правка
      const tr = data.turns[i];
      if (!tr) return false;
      txt = norm(txt);
      if (txt === shown(tr)) return false;
      const prev = data.turns[i - 1], next = data.turns[i + 1];
      const from = tr.words.length ? tr.words[0].s : prev ? prev.end : tr.start || 0;
      const to = tr.words.length ? tr.words[tr.words.length - 1].e : next ? next.start : from;
      const words = align(tr.words, txt, from, to);
      if (!words.length) { data.turns.splice(i, 1); return true; }   // реплику стёрли
      if (words.length === tr.words.length && words.every((w, k) => w === tr.words[k])) return false;
      // время реплики – от разметки голосов; меняется, только если сменились её крайние слова
      upd(i, {words, start: words[0] === tr.words[0] ? tr.start : words[0].s,
        end: words[words.length - 1] === tr.words[tr.words.length - 1] ? tr.end : words[words.length - 1].e});
      return true;
    }
    function splitAt(i, j) {   // реплика i – две: слова до j и с j -> id второй или 0
      const tr = data.turns[i];
      if (!tr || j <= 0 || j >= tr.words.length) return 0;
      const a = tr.words.slice(0, j), b = tr.words.slice(j), id = ++uid;
      data.turns.splice(i, 1, {...tr, words: a, end: a[a.length - 1].e}, {...tr, id, words: b, start: b[0].s, note: ""});
      return id;
    }
    function setSpeaker(list, k) {   // говорящий k у реплик (номера) -> поменялось ли что-то
      let changed = false;
      list.forEach(i => { if (data.turns[i] && data.turns[i].spk !== k) { upd(i, {spk: k}); changed = true; } });
      return changed;
    }
    function mergeSpeakers(src, dst) {   // все реплики src – к dst, карточка src убирается
      if (src === dst || !data.speakers[src] || !data.speakers[dst]) return false;
      const to = k => { const x = k === src ? dst : k; return x > src ? x - 1 : x; };
      data.turns.forEach((tr, i) => { if (to(tr.spk) !== tr.spk) upd(i, {spk: to(tr.spk)}); });
      data.speakers = data.speakers.filter((s, k) => k !== src);
      return true;
    }
    function dropSpeaker(k) {   // человек без реплик – из списка; с репликами – только передать их другому
      change(() => {
        if (data.speakers.length < 2 || !data.speakers[k] || data.turns.some(t => t.spk === k)) return false;
        data.turns.forEach((tr, i) => { if (tr.spk > k) upd(i, {spk: tr.spk - 1}); });
        data.speakers = data.speakers.filter((s, j) => j !== k);
        return true;
      });
    }
    function mergeAt(i) {   // реплика i – к предыдущей (говорящий – от предыдущей)
      if (i <= 0 || i >= data.turns.length) return false;
      const a = data.turns[i - 1], b = data.turns[i];
      data.turns.splice(i - 1, 2, {...a, words: a.words.concat(b.words), end: b.end, note: a.note || b.note});
      return true;
    }
    const freeName = (k, own = -1) => { while (data.speakers.some((s, j) => j !== own && s.name === T`Спикер ${k}`)) k++; return T`Спикер ${k}`; };   // номера идут не подряд, когда людей убирали
    const newSpeaker = name => { data.speakers = [...data.speakers, {name, id: ++uid}]; return data.speakers.length - 1; };

    const mergeTo = (src, dst) => change(() => mergeSpeakers(src, dst));   // все реплики src – к dst
    const give = (ids, k) => change(() => setSpeaker(ids.map(at).filter(i => i >= 0), k));   // реплики (id) – человеку k

    // ---------- реплики: строка живёт, пока жива реплика; меняются только её части
    const op = (k, icon, tip, name) => `<button class="s-btn ghost icon sm" data-op="${k}" data-tip="${tip}" aria-label="${name}">${I(icon)}</button>`;
    const OPS = `<div class="s-ops">${op("up", "arrow-up-to-line", T("Слить с предыдущей репликой (говорящий остаётся от предыдущей)"), T("Слить с предыдущей"))}`
      + `${op("flag", "flag", T("Пометить: нужно проверить"), T("Пометить"))}${op("cut", "trash-2", T("Удалить реплику (шум, не речь)"), T("Удалить реплику"))}</div>`;
    const model = document.createElement("div");   // образец строки: копировать его быстрее, чем каждый раз разбирать разметку
    model.className = "s-turn";
    model.innerHTML = `<button class="s-time" aria-label="${T`Слушать реплику`}"></button><button class="s-who" aria-haspopup="listbox"><i></i><span data-full></span></button>`
      + `<p class="s-say" spellcheck="false" role="textbox" aria-label="${T`Текст реплики`}"></p>${OPS}`;
    try { model.children[2].contentEditable = "plaintext-only"; } catch (x) { model.children[2].contentEditable = "true"; }
    function rowOf(t) { const e = model.cloneNode(true); e.dataset.id = t.id; return e; }
    const PACK = 10;
    function putRow(e, prev) {   // новая строка – после prev (или первой); пачка полна и строка последняя в ней – новая пачка
      let b = prev ? prev.parentNode : box.firstElementChild;
      if (!b || prev && !prev.nextElementSibling && b.children.length >= PACK) { const n = document.createElement("div"); n.className = "bunch"; b ? b.after(n) : box.append(n); n.append(e); }
      else prev ? prev.after(e) : b.prepend(e);
    }
    function dropRow(e) { const b = e.parentNode; e.remove(); if (b && !b.children.length) b.remove(); }
    // слова – отдельными <span> только у звучащей реплики: её подсвечивают по словам
    const sayHtml = (t, full) => t.words.map(x => { const w = h(x.w.trim()); return full ? `<span>${w}</span>` : w; }).join(" ");
    function fillRow(e, t, first) {
      const k = t.spk, s = data.speakers[k] || {name: "?"};
      if (e._t === t && e._name === s.name && e._first === first) return;
      e._name = s.name; e._first = first;
      e.classList.toggle("flag", !!t.note); e.classList.toggle("first", first);
      e.querySelector("[data-op=flag]").setAttribute("aria-pressed", String(!!t.note));
      const w = e.querySelector(".s-who");
      if (w.dataset.k !== String(k) || w.lastChild.textContent !== s.name) {
        const moved = w.dataset.k !== undefined && w.dataset.k !== String(k);
        w.dataset.k = k; w.style.setProperty("--v", `var(--v${k % 8})`); w.lastChild.textContent = s.name;
        if (moved) soykaUI.move(w, {opacity: [0, 1], transform: ["translateX(-8px)", "none"]}, {duration: 350, easing: soykaUI.ease("spring")});
      }
      if (e._t === t) return;
      e._t = t; e.querySelector(".s-time").textContent = clockOf(t.start);
      const p = e.querySelector(".s-say"), html = sayHtml(t);
      if (p._html !== html || norm(p.textContent) !== shown(t)) { p.innerHTML = html; p._html = html; p._full = false; }
    }
    function sync(still) {
      const live = new Set(data.turns.map(t => t.id)); let prev = null;
      for (const [id, e] of rows) if (!live.has(id)) {
        rows.delete(id); picked.delete(id); e.inert = true; delete e.dataset.id;
        still || calm() ? dropRow(e) : soykaUI.leave(e).then(() => dropRow(e));
      }
      data.turns.forEach((t, i) => {
        let e = rows.get(t.id); const fresh = !e;
        if (fresh) rows.set(t.id, e = rowOf(t));
        fillRow(e, t, !i);
        if (fresh) { putRow(e, prev); if (!still) { e.hidden = true; soykaUI.back(e); } }
        prev = e;
      });
      drawVoices(still); marks(); findSoon(); host.changed();
    }
    function marks() {   // выделенные и звучащая; полоса «Выделено» над плеером
      for (const [id, e] of rows) { e.classList.toggle("sel", picked.has(id)); e.classList.toggle("on", id === heardId); }
      const n = picked.size, key = n ? data.speakers.map(s => s.name).join("\n") : "";
      if (n && bulk.hidden) { bulk.hidden = false; soykaUI.move(bulk, {opacity: [0, 1], transform: ["translateY(16px) scale(.96)", "none"]}, {duration: 350, easing: soykaUI.ease("spring")}); }
      root.classList.toggle("many", !!n);
      if (!n) { bulk.hidden = true; bulk._key = ""; return; }
      if (bulk._key !== key) {
        bulk._key = key;
        bulk.innerHTML = `<b>${T`Выделено:`} <span></span></b>${data.speakers.slice(0, 9).map((s, k) => `<button class="s-btn ghost sm" data-to="${k}" style="--v:var(--v${k % 8})"><i class="dot"></i><span>${h(s.name)}</span><kbd class="s-kbd">${k + 1}</kbd></button>`).join("")}`
          + `<button class="s-btn ghost icon sm" data-to="more" data-tip="${T`Ещё`}" aria-label="${T`Ещё`}">${I("ellipsis")}</button><button class="s-btn ghost sm off" data-to="off">${T`Снять`}</button>`;
        const more = bulk.querySelector("[data-to=more]"), l = [...bulk.querySelectorAll("[style]")], over = () => bulk.scrollWidth > bulk.clientWidth;
        more.style.display = "none";   // кто не поместился – под «…»
        if (data.speakers.length > 9 || over()) { more.style.display = ""; while (l.length && over()) l.pop().remove(); }
      }
      bulk.querySelector("b span").textContent = n;
    }
    const onResize = () => { if (picked.size) { bulk._key = ""; marks(); } };
    addEventListener("resize", onResize);
    function pick(id, how) {
      if (how === "range" && anchor && at(anchor) >= 0) {
        picked.clear();
        const [a, b] = [at(anchor), at(id)].sort((x, y) => x - y);
        data.turns.slice(a, b + 1).forEach(t => picked.add(t.id));
      } else { picked.has(id) ? picked.delete(id) : picked.add(id); anchor = id; }
      marks();
    }
    // список «кто говорит»: люди этой расшифровки и «Новый человек»
    const whoList = (value, done) => [data.speakers.map((s, k) => ({text: s.name, dot: k % 8, key: k < 9 ? k + 1 : "", k}))
      .concat("-", {icon: "user-plus", text: T("Новый человек"), k: -1}), {role: "listbox", value, pick: (t, it) => done(it.k)}];
    const giveNew = ids => change(() => {   // реплики – новому человеку: одним шагом отмены
      setSpeaker(ids.map(at).filter(i => i >= 0), newSpeaker(freeName(data.speakers.length + 1)));
      return true;
    });
    const toWho = (ids, k) => k < 0 ? giveNew(ids) : give(ids, k);

    // Ctrl и Shift превращают всю строку в зону выделения: кнопки в ней и текст в это время не нажимаются
    const picking = e => { const row = (e.ctrlKey || e.metaKey || e.shiftKey) && e.target.closest(".s-turn[data-id]"); return row && !row.querySelector(".s-say:focus") ? row : null; };
    const pickMode = on => root.classList.toggle("picking", on);
    box.addEventListener("mousedown", e => { if (!e.button && picking(e)) { e.preventDefault(); e.stopPropagation(); } }, true);
    box.addEventListener("click", e => {
      const row = picking(e);
      if (!row) return;
      e.preventDefault(); e.stopPropagation();
      const id = +row.dataset.id, a = document.activeElement;
      if (a && a !== document.body) a.blur();
      if (at(id) >= 0) pick(id, e.shiftKey ? "range" : "one");
    }, true);
    box.addEventListener("pointermove", e => pickMode(e.ctrlKey || e.metaKey || e.shiftKey));
    box.addEventListener("pointerleave", () => pickMode(false));
    const onKeyMode = e => { if ((e.key === "Control" || e.key === "Shift") && onScreen() && !document.activeElement.matches(".s-say,input") && box.matches(":hover")) pickMode(true); };   // при наборе заглавных строки не мигают
    const onKeyUp = e => { if (e.key === "Control" || e.key === "Shift") pickMode(e.ctrlKey || e.shiftKey); };
    const onBlur = () => { pickMode(false); holdEnd(true); };
    addEventListener("keydown", onKeyMode); addEventListener("keyup", onKeyUp); addEventListener("blur", onBlur);
    box.addEventListener("click", e => {
      const row = e.target.closest(".s-turn[data-id]");
      if (!row) return;
      const id = +row.dataset.id, i = at(id);
      if (i < 0) return;
      let b;
      anchor = id;
      if (picked.size && !e.target.closest("button")) { picked.clear(); marks(); }   // обычный щелчок снимает выделение; кнопки его не трогают
      if (e.target.closest(".s-time")) playTurn(id);
      else if ((b = e.target.closest(".s-who"))) soykaUI.pop(b, ...whoList(data.speakers[data.turns[i].spk].name, k => toWho(picked.has(id) ? [...picked] : [id], k)));
      else if ((b = e.target.closest("[data-op]"))) {
        const o = b.dataset.op;
        if (o === "up") change(() => mergeAt(at(id)));
        else if (o === "flag") change(() => { const j = at(id); upd(j, {note: data.turns[j].note ? "" : "проверить"}); return true; });
        else {
          const t = data.turns[i], who = data.speakers[t.spk];
          change(() => { data.turns.splice(at(id), 1); return true; });
          soykaUI.toast(T("Реплика удалена"), {undo: () => { if (alive && at(t.id) < 0) change(() => {
            const j = data.turns.findIndex(x => x.start > t.start);
            let k = data.speakers.findIndex(s => s.id === who.id);   // номер мог сдвинуться, а имя – смениться
            if (k < 0) k = data.speakers.findIndex(s => s.name === who.name);
            if (k < 0) k = newSpeaker(who.name);   // убрали или слили с другим – вернуть человека
            data.turns.splice(j < 0 ? data.turns.length : j, 0, {...t, spk: k});
            return true;
          }); }});
        }
      }
    });
    bulk.addEventListener("click", e => {
      const b = e.target.closest("[data-to]");
      if (!b) return;
      const k = b.dataset.to;
      if (k === "off") { picked.clear(); marks(); }
      else if (k === "more") soykaUI.pop(b, ...whoList("", j => toWho([...picked], j)));
      else give([...picked], +k);
    });

    // ---------- текст
    const caret = p => { const s = getSelection(); if (!s.rangeCount || !p.contains(s.anchorNode)) return ""; const r = document.createRange(); r.selectNodeContents(p); r.setEnd(s.anchorNode, s.anchorOffset); return r.toString(); };
    const sayOf = p => p.cloneNode(true).textContent;   // текст без подложки звучащего слова (в ней текста нет)
    function focusAt(id, n) {   // курсор в реплику на символ n
      const e = rows.get(id);
      if (!e) return;
      const p = e.querySelector(".s-say");
      p.focus({preventScroll: true}); e.scrollIntoView({block: "nearest"});
      const w = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
      let x;
      while ((x = w.nextNode())) { if (n <= x.length) return getSelection().collapse(x, n); n -= x.length; }
      getSelection().selectAllChildren(p); getSelection().collapseToEnd();
    }
    box.addEventListener("focusin", e => { if (e.target.matches(".s-say") && e.target.querySelector(".s-now")) soykaUI.hear(null); });
    box.addEventListener("focusout", e => {
      const row = e.target.matches(".s-say") && e.target.closest(".s-turn[data-id]");
      if (row && !quiet) change(() => setText(at(+row.dataset.id), sayOf(e.target)));
    });
    box.addEventListener("input", () => host.changed());
    box.addEventListener("keydown", e => {
      const p = e.target;
      if (!p.matches(".s-say")) return;
      const id = +p.closest(".s-turn").dataset.id, i = at(id), s = getSelection();
      if (i < 0) return;
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); p.innerHTML = p._html; p._full = false; quiet = true; p.blur(); quiet = false; host.changed(); }
      else if (e.key === "Enter") {   // разрезать у курсора
        e.preventDefault();
        if (e.isComposing) return;
        const [a, b] = cutAt(p.textContent, caret(p).length), n = tokens(a).length;
        let next = 0;
        change(() => { const c = setText(at(id), a + " " + b); if (at(id) >= 0) next = splitAt(at(id), n); return c || next; }, () => next && focusAt(next, 0));
        if (!next) { quiet = true; p.blur(); quiet = false; }
      } else if (s.isCollapsed && e.key === "Backspace" && i > 0 && !caret(p).length) {   // в начале – слить с предыдущей
        e.preventDefault();
        const up = data.turns[i - 1], n = shown(up).length + 1;
        change(() => { setText(at(id), p.textContent); return at(id) < 0 || mergeAt(at(id)); }, () => focusAt(up.id, n));
      } else if (s.isCollapsed && e.key === "Delete" && i < data.turns.length - 1 && caret(p).length === p.textContent.length) {   // в конце – со следующей
        e.preventDefault();
        const n = norm(p.textContent).length + 1, down = data.turns[i + 1].id;
        change(() => { setText(at(id), p.textContent); return at(id) < 0 || mergeAt(at(down)); }, () => focusAt(id, n));
      }
    });
    const typed = () => {   // текст правят, но ещё не вышли из него – тоже правка
      const a = document.activeElement;
      if (!a) return false;
      if (a.matches(".s-say") && box.contains(a)) { const row = a.closest(".s-turn"); return !!row && !!row._t && norm(sayOf(a)) !== shown(row._t); }
      return nameEdit >= 0 && a.matches(".voice.edit input") && side.contains(a) && !!a.value.trim() && !!data.speakers[nameEdit] && a.value.trim() !== data.speakers[nameEdit].name;
    };

    // ---------- участники: номер – клавиша, которой реплика отдаётся человеку
    function drawVoices(still) {
      const total = {};
      data.turns.forEach(t => { total[t.spk] = (total[t.spk] || 0) + (t.end - t.start); });
      while (cards.length > data.speakers.length) { const e = cards.pop(); delete e.dataset.k; still || calm() ? e.remove() : soykaUI.leave(e).then(() => e.remove()); }
      data.speakers.forEach((s, k) => {
        let e = cards[k]; const fresh = !e;
        if (fresh) { e = cards[k] = document.createElement("div"); e.className = "voice"; e.style.setProperty("--v", `var(--v${k % 8})`); e.dataset.k = k; }
        const edit = nameEdit === k, idle = total[k] === undefined, key = `${s.name}|${edit}|${data.speakers.length > 1}|${idle}`;
        if (e._html !== key) {
          e._html = key; e.classList.toggle("edit", edit);
          e.innerHTML = `<span class="num"></span>` + (edit ? `<div class="s-input"><input value="${h(s.name)}" aria-label="${T`Имя`}" maxlength="200" spellcheck="false"></div>`
            : `<div style="min-width:0"><div class="nm" data-full>${h(s.name)}</div><span class="s-meta"></span></div><div class="acts"><button class="s-btn ghost icon" data-v-ren data-tip="${T`Переименовать`}" aria-label="${T`Переименовать ${h(s.name)}`}">${I("pencil")}</button>`
              + (data.speakers.length < 2 ? "" : idle ? `<button class="s-btn ghost icon" data-v-drop data-tip="${T`Убрать из участников`}" aria-label="${T`Убрать ${h(s.name)}`}">${I("x")}</button>`
              : `<button class="s-btn ghost icon" data-v-give data-tip="${T`Все реплики – другому человеку`}" aria-label="${T`Все реплики – другому человеку`}">${I("arrow-right-left")}</button>`) + `</div>`);
        }
        e.querySelector(".num").textContent = k < 9 ? k + 1 : "";
        const m = e.querySelector(".s-meta"); if (m) m.textContent = clockOf(total[k] || 0);
        if (fresh) { side.append(e); if (!still) { e.hidden = true; soykaUI.back(e); } }
      });
    }
    function rename(k) {   // имя человека: под полем – сохранённые голоса, которых здесь ещё нет
      nameEdit = k; drawVoices();
      const card = cards[k], f = card.querySelector("input"), names = () => (host.people() || []).filter(p => !data.speakers.some(s => s.name === p));
      let over = false;
      f.focus(); f.select();
      const end = (ok, v = f.value) => {
        if (over) return;
        over = true; nameEdit = -1; hide(); v = v.trim() || freeName(k + 1, k);
        if (!(ok && data.speakers[k] && v !== data.speakers[k].name && change(() => { data.speakers = data.speakers.map((s, j) => j === k ? {...s, name: v} : s); return true; }))) drawVoices();
        host.changed();
      };
      const back = () => { const b = cards[k] && cards[k].querySelector("[data-v-ren]"); if (b) b.focus(); };
      const hide = soykaUI.suggest(f, names, (s, key) => { end(true, s); if (key) back(); });
      f.oninput = () => host.changed();
      f.onblur = () => end(true);
      f.onkeydown = e => {
        e.stopPropagation();
        if (e.key === "Enter" || e.key === "Escape") { e.preventDefault(); end(e.key === "Enter"); back(); }
      };
    }
    const off = new AbortController(), own = {signal: off.signal};   // колонка остаётся после destroy – её подписки снять
    side.addEventListener("click", e => {
      const card = e.target.closest(".voice");
      if (!card || card.dataset.k === undefined) return;
      const k = +card.dataset.k;
      let b;
      if (e.target.closest("[data-v-ren]")) rename(k);
      else if (e.target.closest("[data-v-drop]")) dropSpeaker(k);
      else if ((b = e.target.closest("[data-v-give]"))) soykaUI.pop(b, data.speakers.map((s, j) => ({text: s.name, dot: j % 8, j})).filter(x => x.j !== k), {pick: (t, it) => mergeTo(k, it.j)});
    }, own);
    side.addEventListener("dblclick", e => { const c = e.target.closest(".voice:not(.edit)"); if (c && e.target.closest(".nm")) rename(+c.dataset.k); }, own);
    // карточку тянут мышью сами: встроенное перетаскивание в WebView2 идёт через Windows и тормозит.
    // На другую карточку – все реплики ей, на строку – эта реплика (или выделенные) к этому человеку
    side.addEventListener("pointerdown", e => {
      const c = e.target.closest(".voice:not(.edit)");
      if (!c || e.button || e.target.closest("button") || c.dataset.k === undefined) return;
      e.preventDefault();
      if (document.activeElement) document.activeElement.blur();   // недописанный текст – сохранить до правки
      hold = {k: +c.dataset.k, card: c, x: e.clientX, y: e.clientY, v: soykaUI.track()}; hold.v.add(e);
    }, own);
    const onMove = e => {
      if (!hold) return;
      if (!(e.buttons & 1) || !data.speakers[hold.k]) return holdEnd(true);
      hold.v.add(e);
      if (!hold.el) {
        if (Math.abs(e.clientX - hold.x) + Math.abs(e.clientY - hold.y) < 5) return;   // ещё щелчок, не перетаскивание
        hold.el = document.createElement("div"); hold.el.className = "s-person held s-app";
        hold.el.style.setProperty("--v", `var(--v${hold.k % 8})`); hold.el.innerHTML = "<i></i><span></span>";
        document.body.append(hold.el); document.body.classList.add("holding"); hold.card.classList.add("from");
      }
      const u = document.elementFromPoint(e.clientX, e.clientY), card = u && u.closest(".voice[data-k]"), row = u && u.closest(".s-turn[data-id]");
      const to = card && side.contains(card) ? (+card.dataset.k === hold.k ? null : card) : row && box.contains(row) ? row : null;
      if (hold.to !== to) { if (hold.to) hold.to.classList.remove("aim"); hold.to = to; if (to) to.classList.add("aim"); }
      const name = data.speakers[hold.k].name;
      hold.el.lastChild.textContent = !to ? name : to === card ? T`Все реплики «${name}» → «${data.speakers[+to.dataset.k].name}»`
        : picked.has(+to.dataset.id) && picked.size > 1 ? T`Выделенные (${picked.size}) → «${name}»` : T`Реплика → «${name}»`;
      hold.at = [Math.min(e.clientX + 14, innerWidth - hold.el.offsetWidth - 8), e.clientY + 10]; hold.el.style.transform = `translate(${hold.at[0]}px,${hold.at[1]}px)`;
      const r = box.getBoundingClientRect();
      if (to === row && row) { if (e.clientY < r.top + 40) box.scrollTop -= 12; else if (e.clientY > r.bottom - 110) box.scrollTop += 12; }
    };
    function holdEnd(cancel) {
      const d = hold; hold = null;
      if (!d || !d.el) return;
      document.body.classList.remove("holding"); d.card.classList.remove("from");
      if (d.to) d.to.classList.remove("aim");
      const to = cancel !== true && d.to && d.to.isConnected && data.speakers[d.k] ? d.to : null, id = to && to.dataset.k === undefined ? +to.dataset.id : 0, dst = to && !id ? +to.dataset.k : -1;
      // отпустили: плашка летит с той же скоростью в цель, мимо цели – обратно в свою карточку
      const spot = to ? to.querySelector(id ? ".s-who i" : ".num") : d.card.querySelector(".num"), r = spot && spot.getBoundingClientRect(), fly = soykaUI.springy() && r && r.width;
      if (fly) soykaUI.toss(d.el, d.at, r, d.v.get(), !!to); else d.el.remove();
      if (to) id ? give(picked.has(id) ? [...picked] : [id], d.k) : mergeTo(d.k, dst);   // правка – сразу, летит только плашка: Ctrl+S и закрытие окна её уже видят
    }
    const onUp = () => holdEnd(), onCancel = () => holdEnd(true);
    addEventListener("pointermove", onMove); addEventListener("pointerup", onUp); addEventListener("pointercancel", onCancel);

    // ---------- звук: время у реплики играет её до конца; звучащее слово подсвечено
    function playTurn(id) {
      const t = data.turns[at(id)];
      if (heardId === id && host.playing()) return host.pause();
      heardId = id; marks();
      host.play(Math.max(0, t.start - 0.1), t.end + 0.15);
    }
    ["wheel", "pointerdown"].forEach(n => box.addEventListener(n, () => { saw = performance.now(); }, {passive: true}));
    let said = null;   // звучащее слово
    host.onTime(t => {
      if (t == null || !onScreen()) return;
      const inside = tr => tr && t >= tr.start && t <= tr.end + 0.3;
      let tr = data.turns[at(heardId)];
      if (!inside(tr)) {   // реплики перекрываются: подсвечена та, что выбрали
        tr = data.turns.find(inside);
        if (tr && tr.id !== heardId) { heardId = tr.id; marks(); if (host.playing() && performance.now() - saw > 3000) reach(rows.get(tr.id), "nearest"); }
      }
      const e = tr && rows.get(tr.id), p = e && e.querySelector(".s-say");
      if (!p || document.activeElement === p || !host.playing()) return;
      let k = tr.words.findIndex(w => t <= w.e); if (k < 0) k = tr.words.length - 1;
      if (!p._full) { p.innerHTML = sayHtml(tr, true); p._full = true; findSoon(); }
      const w = p.querySelectorAll("span")[k];
      if (w && (w !== said || !p.querySelector(".s-now"))) soykaUI.hear(said = w);   // место слова меряется, только когда слово сменилось
    });
    function reach(e, block = "center") {   // к реплике: рядом – плавно, далеко – сразу
      if (!e) return;
      const r = e.getBoundingClientRect(), b = box.getBoundingClientRect(), near = r.bottom > b.top - b.height && r.top < b.bottom + b.height;
      near && !calm() ? e.scrollIntoView({block, behavior: "smooth"}) : settle(e, () => e.scrollIntoView({block}));
    }
    // высоты строк за краем примерные, настоящие появляются при подходе: повторять, пока место не перестанет сдвигаться
    function settle(e, put) {
      const mine = saw; let same = 0, n = 0, was = NaN;
      const go = () => {
        if (!e.isConnected || saw !== mine || !onScreen()) return;
        put();
        const y = e.getBoundingClientRect().top;
        same = Math.abs(y - was) < 1 ? same + 1 : 0; was = y;
        if (same < 3 && ++n < 20) requestAnimationFrame(go);
      };
      go();
    }
    // место в тексте: первая видимая строка и её сдвиг – вкладку спрятали и показали, текст там же
    function topRow() {   // сначала пачка, потом строка в ней: 1500 строк подряд не измерять
      const y = box.getBoundingClientRect().top, first = l => [...l].find(e => e.getBoundingClientRect().bottom > y), b = first(box.children);
      const e = b && first([...b.children].filter(e => e.dataset.id)); return e ? [+e.dataset.id, e.getBoundingClientRect().top - y] : null;
    }
    const spot = () => box.scrollTop ? topRow() || 0 : 0;
    function toSpot(s) { const e = s && rows.get(s[0]); if (e) settle(e, () => { box.scrollTop += e.getBoundingClientRect().top - box.getBoundingClientRect().top - s[1]; }); }
    const topIndex = () => { const s = topRow(); return s ? Math.max(0, at(s[0])) : 0; };

    // ---------- к следующей помеченной реплике: после прошлой помеченной, иначе после выделенной или первой видимой
    function nextFlag() {
      const all = data.turns.filter(t => t.note);
      if (!all.length) return;
      const from = at(lastFlag) >= 0 ? at(lastFlag) : picked.size === 1 ? at([...picked][0]) : topIndex() - 1;
      const t = all.find(x => at(x.id) > from) || all[0], e = rows.get(t.id);
      lastFlag = t.id;
      reach(e);
      if (!calm()) e.animate({backgroundColor: ["var(--warning-bg)", "var(--warning-bg)", "transparent"]}, {duration: 1400, easing: "ease-out"});
    }

    // ---------- найти и заменить (Ctrl+F / Ctrl+H): окно как в Word, текст за ним правится
    let hits = [], hit = -1, fSoon = 0, fFrom = -1, keep = null;
    const fOn = () => finder === fapi && fnd && !fnd.hidden;
    const tell = t => { F("fMsg").textContent = t; };
    const textOf = id => sayOf(rows.get(id).querySelector(".s-say"));
    function remember(k, v) { v = norm(v); if (v) HIST[k] = [v, ...HIST[k].filter(x => x !== v)].slice(0, 10); }
    function findRe() {
      const q = norm(F("fQ").value);
      if (!q) return null;
      const b = reEsc(q).replace(/ /g, "\\s+");
      return new RegExp(F("fW").checked ? `(?<![\\p{L}\\p{N}_])${b}(?![\\p{L}\\p{N}_])` : b, "gu" + (F("fC").checked ? "" : "i"));
    }
    function rangeOf(m) {   // совпадение -> Range по текстовым узлам строки
      const e = rows.get(m.id);
      if (!e) return null;
      const w = document.createTreeWalker(e.querySelector(".s-say"), NodeFilter.SHOW_TEXT), r = document.createRange();
      let pos = 0, x, on = false;
      while ((x = w.nextNode())) {
        const z = pos + x.length;
        if (!on && m.a <= z) { r.setStart(x, m.a - pos); on = true; }
        if (on && m.b <= z) { r.setEnd(x, m.b - pos); return r; }
        pos = z;
      }
      return null;
    }
    function paint() {
      if (!HL) return;
      if (!fOn()) return;
      const all = new Highlight(), one = new Highlight();
      hits.forEach((m, k) => { const r = rangeOf(m); if (r) (k === hit ? one : all).add(r); });
      CSS.highlights.set("s-find", all); CSS.highlights.set("s-find-cur", one);
    }
    function findRun() {   // все совпадения заново (текст строк, как он виден)
      cancelAnimationFrame(fSoon); fSoon = 0;
      if (!fOn()) return;
      const re = findRe();
      hits = [];
      if (re) data.turns.forEach(t => { if (rows.has(t.id)) for (const m of textOf(t.id).matchAll(re)) hits.push({id: t.id, a: m.index, b: m.index + m[0].length}); });
      hit = keep ? hits.findIndex(m => m.id === keep.id && m.a === keep.a) : -1;
      if (hit < 0) keep = null;
      paint();
      tell(!re ? "" : !hits.length ? T("Не найдено") : hit < 0 ? T`Найдено: ${hits.length}` : T`Найдено: ${hit + 1} из ${hits.length}`);
    }
    function findSoon() { if (fOn() && !fSoon) fSoon = requestAnimationFrame(() => { fSoon = 0; findRun(); }); }
    function showHit(k, note2) {
      hit = k; keep = {id: hits[k].id, a: hits[k].a}; paint();
      const e = rows.get(hits[k].id);
      e.scrollIntoView({block: "center"});
      const r = e.getBoundingClientRect(), f = fnd.getBoundingClientRect();   // окно поиска не закрывает найденное
      if (r.bottom > f.top && r.top < f.bottom && r.right > f.left && r.left < f.right)
        box.scrollTop += r.top - (box.getBoundingClientRect().bottom - f.bottom > r.height + 24 ? f.bottom + 12 : f.top - r.height - 12);
      tell(T`Найдено: ${k + 1} из ${hits.length}` + (note2 ? ` · ${note2}` : ""));
    }
    function findNext(d = 1) {
      remember("q", F("fQ").value);
      findRun();
      const n = hits.length;
      if (!n) return;
      let k, note2 = "";
      if (hit >= 0) k = hit + d;
      else {   // с курсора в тексте, иначе – с первой видимой реплики
        const from = fFrom >= 0 ? fFrom : topIndex();
        fFrom = -1;
        k = d > 0 ? hits.findIndex(m => at(m.id) >= from) : hits.findLastIndex(m => at(m.id) < from);
        if (k < 0) k = d > 0 ? n : -1;
      }
      if (k >= n) { k = 0; note2 = T("дошли до конца, продолжили с начала"); }
      if (k < 0) { k = n - 1; note2 = T("дошли до начала, продолжили с конца"); }
      showHit(k, note2);
    }
    const caseLike = (found, rep) => F("fC").checked || !rep || found[0] === found[0].toLowerCase() || rep[0] !== rep[0].toLowerCase() ? rep : rep[0].toUpperCase() + rep.slice(1);   // «Привет» -> «Здравствуйте»
    function replaceOne() {
      remember("q", F("fQ").value); remember("r", F("fR").value);
      findRun();
      if (hit < 0) return findNext(1);   // как в Word: сначала показать, что заменят
      const m = hits[hit], t = textOf(m.id), rep = caseLike(t.slice(m.a, m.b), norm(F("fR").value)), i = at(m.id);
      change(() => setText(i, t.slice(0, m.a) + rep + t.slice(m.b)));
      keep = null; findRun();
      if (!hits.length) return tell(T("Заменено. Больше не найдено"));
      const gone = at(m.id) < 0, from = rep ? m.a + rep.length : Math.max(m.a - 1, 0);
      const k = hits.findIndex(x => gone ? at(x.id) >= i : at(x.id) > i || (x.id === m.id && x.a >= from));
      showHit(k < 0 ? 0 : k, k < 0 ? T("заменено, дошли до конца, продолжили с начала") : T("заменено"));
    }
    function replaceAll() {
      remember("q", F("fQ").value); remember("r", F("fR").value);
      const re = findRe();
      if (!re) return;
      const rep = norm(F("fR").value), texts = data.turns.map(t => [t.id, textOf(t.id)]);
      let n = 0, k = 0;
      change(() => {
        for (const [id, s] of texts) {
          let c = 0;
          const nt = s.replace(re, f => { c++; return caseLike(f, rep); });
          if (c && setText(at(id), nt)) { n += c; k++; }
        }
        return n > 0;
      });
      keep = null; findRun();
      tell(n ? T`Заменено: ${n} в ${k} ${plural(k, T("реплике"), T("репликах"), T("репликах"))} (Ctrl+Z – вернуть)` : T("Не найдено"));
    }
    function findTab(t) {
      fnd.classList.toggle("rep", t === "rep");
      soykaUI.choose(fnd.querySelector(`[data-f="${t}"]`));
      const f = t === "rep" && F("fQ").value ? F("fR") : F("fQ");
      f.focus(); f.select();
    }
    let fBack = null, fAt = null;
    function findOpen(t) {
      if (!fnd) return;
      if (finder && finder !== fapi) finder.close();
      const s = getSelection(), inText = s.rangeCount && box.contains(s.anchorNode);
      const w = inText && !s.isCollapsed ? norm(s.toString()) : "", row = inText && s.anchorNode.parentElement && s.anchorNode.parentElement.closest(".s-turn[data-id]");
      if (w && w.length <= 60) F("fQ").value = w;   // выделенное слово – в «Найти»
      fFrom = row ? at(+row.dataset.id) : -1;   // «Найти далее» – с курсора, как в Word
      hit = -1; keep = null; finder = fapi;
      ["q", "r"].forEach(k => { F(`f${k.toUpperCase()}l`).innerHTML = HIST[k].map(v => `<option value="${h(v)}">`).join(""); });
      const fresh = fnd.hidden;
      if (fresh) {   // закроют – фокус и курсор туда, откуда открыли; место – номером знака: строку перерисуют, пока фокус в поиске
        fBack = document.activeElement; fAt = null;
        const say = inText && s.focusNode && (s.focusNode.nodeType === 1 ? s.focusNode : s.focusNode.parentElement).closest(".s-say"), tr = say && say.closest(".s-turn[data-id]");
        if (tr) { const pre = document.createRange(); pre.selectNodeContents(say); pre.setEnd(s.focusNode, s.focusOffset); const n = pre.toString().length; fAt = {id: +tr.dataset.id, a: n, b: n}; }
      }
      fnd.hidden = false;
      if (fresh) { soykaUI.place(fnd.querySelector(".s-seg"), true); soykaUI.move(fnd, {opacity: [0, 1], transform: ["translateY(-8px) scale(.96)", "none"]}, {duration: 350, easing: soykaUI.ease("spring")}); }
      findTab(t);
      findRun();
    }
    function findClose() {
      if (finder !== fapi) return;
      finder = null;
      const was = fBack, sel = fAt && rangeOf(fAt), cur = hit >= 0 && hits[hit] ? rangeOf(hits[hit]) : null; fBack = fAt = null;
      if (fnd && fnd.contains(document.activeElement)) {
        if (was && was.isConnected && was.offsetParent && was.matches(".s-say") && box.contains(was)) {
          // из текста: курсор – у найденного слова, как в Word; ничего не нашли – где был
          const r = cur || sel, say = r && r.startContainer.parentElement && r.startContainer.parentElement.closest(".s-say");
          (say || was).focus({preventScroll: true});
          if (r && say) { r.collapse(false); getSelection().removeAllRanges(); getSelection().addRange(r); }
        } else (was && was.isConnected && was.offsetParent && was !== document.body ? was : document.getElementById("rvFind")).focus({preventScroll: true});
      }
      if (fnd) fnd.hidden = true;
      hits = []; hit = -1; keep = null;
      if (HL) { CSS.highlights.delete("s-find"); CSS.highlights.delete("s-find-cur"); }
    }
    const fapi = {close: findClose, find: () => findTab("find"), rep: () => findTab("rep"), one: replaceOne, all: replaceAll, next: () => findNext(1),
      go: findNext, run: findRun, reset: () => { keep = null; hit = -1; findRun(); }};

    // ---------- клавиши: цифра – говорящий у выделенных (или звучащей), Esc – снять выделение, Ctrl+Z/Y, Ctrl+F/H
    function onKey(e) {
      if (!onScreen() || document.querySelector("dialog[open]")) return;   // вкладка не видна или открыт вопрос – не её клавиши
      if (hold) { if (e.key === "Escape") { e.preventDefault(); holdEnd(true); } return; }
      if (e.target.closest && e.target.closest(".s-pop")) return;   // в меню свои клавиши
      const t = e.target, typing = t.isContentEditable || t.matches("input:not([type=checkbox]):not([type=range]),textarea,select"), ctrl = e.ctrlKey || e.metaKey;
      if (!ctrl && !typing && !e.altKey) {
        const n = /^(Digit|Numpad)([1-9])$/.exec(e.code);
        if (n && e.key === n[2] && data.speakers[+n[2] - 1]) {   // цифра (и NumLock включён)
          const l = picked.size ? [...picked] : heardId && at(heardId) >= 0 ? [heardId] : [];
          if (l.length) { e.preventDefault(); give(l, +n[2] - 1); }
          return;
        }
        if (e.key === "Escape" && picked.size) { picked.clear(); marks(); return; }
      }
      if (!ctrl || e.altKey) return;
      if (!e.shiftKey && (e.code === "KeyF" || e.code === "KeyH")) { e.preventDefault(); return findOpen(e.code === "KeyH" ? "rep" : "find"); }
      const back = e.code === "KeyZ" && !e.shiftKey, fwd = e.code === "KeyY" || (e.code === "KeyZ" && e.shiftKey);
      if (!back && !fwd) return;
      if (t.matches && t.matches(".s-say") && box.contains(t)) {
        const row = t.closest(".s-turn");
        if (row && row._t && norm(sayOf(t)) !== shown(row._t)) return;   // набор – отменяет браузер
        quiet = true; t.blur(); quiet = false;
      } else if (typing) return;   // у поля своя отмена
      e.preventDefault();
      back ? step(undo, redo) : step(redo, undo);
    }
    document.addEventListener("keydown", onKey);

    load();
    sync(true);
    if (edits) host.status(T`правок: ${edits}, черновик`);

    return {
      get edits() { return edits; },
      get title() { return data.title; },
      get dirty() { return dirty; },   // отличается от применённого (отмена до него – уже нет)
      get typed() { return typed(); },
      get canUndo() { return undo.length > 0; },
      get canRedo() { return redo.length > 0; },
      undo: () => step(undo, redo), redo: () => step(redo, undo),
      finish() {   // недописанный текст или имя – в правки
        const a = document.activeElement;
        if (a && (root.contains(a) || side.contains(a))) a.blur();
      },
      // для «Применить»: данные с отметкой времени и числом правок (текст в фокусе сначала дописывается)
      payload() {
        this.finish();
        sent = sig();
        return {...clone(bare()), saved: new Date().toISOString(), edits};
      },
      applied() { before = applied; applied = sent; dirty = sig() !== applied; host.changed(); },   // применилось то, что отдали
      failed() { applied = before; dirty = sig() !== applied; host.changed(); },                   // не применилось
      reset() { host.saveDraft(null); host.draft = null; load(); box.innerHTML = ""; rows.clear(); cards.forEach(e => e.remove()); cards.length = 0; box.scrollTop = 0; sync(true); host.status(""); },
      keepDraft() { host.saveDraft({...bare(), edits, when: new Date().toLocaleString(LOCALE)}); },   // черновик – как сейчас
      // тёзки: «другой человек» получает новое имя (в файле правок оно уже есть)
      rename(answers) {
        const fix = list => list.map(s => answers[s.name] ? {...s, name: answers[s.name]} : s);
        data.speakers = fix(data.speakers);
        [...undo, ...redo].forEach(x => { x.speakers = fix(x.speakers); });   // отмена не вернёт прежнее имя
        const re = v => { if (!v) return v; const x = JSON.parse(v); x[1] = x[1].map(n => answers[n] || n); return JSON.stringify(x); };
        applied = re(applied); sent = re(sent); before = re(before); dirty = sig() !== applied;   // правки, сделанные пока применялось, остаются неприменёнными
        sync(true);
      },
      get people() { return data.speakers.map(s => s.name); },
      addVoice(name) {
        name = norm(name);
        if (name && !data.speakers.some(s => s.name.toLowerCase() === name.toLowerCase())) change(() => { newSpeaker(name); return true; });
      },
      find: tab => findOpen(tab),   // "find" | "rep"
      nextFlag,
      get flagged() { return data.turns.some(t => t.note); },
      lane() {   // лента в плеере: кто когда говорит, [с, по, номер цвета]; промежуток меньше секунды – без разрыва
        const T = data.turns, l = T.map((t, i) => [t.start, T[i + 1] && T[i + 1].start - t.end < 1 ? T[i + 1].start : t.end, t.spk % 8]);
        l.sig = l.map(x => x.join(":")).join(); return l;
      },
      show(on) {   // вкладку показали или спрятали: место в тексте – прежнее, подсветка звучащего слова – своя
        if (!on) { spotAt = spot(); soykaUI.hear(null); findClose(); holdEnd(true); return; }
        toSpot(spotAt); spotAt = 0;
      },
      reach(sec) {   // в плеере перешли к месту: показать реплику
        const t = data.turns.find(x => sec >= x.start && sec <= x.end + 0.3) || data.turns.find(x => x.start >= sec);
        if (t) { heardId = t.id; marks(); saw = 0; reach(rows.get(t.id)); }
      },
      destroy() {
        alive = false; off.abort(); glass.drop(bulk); holdEnd(true); findClose(); soykaUI.hear(null);
        document.removeEventListener("keydown", onKey);
        removeEventListener("resize", onResize); removeEventListener("keydown", onKeyMode); removeEventListener("keyup", onKeyUp); removeEventListener("blur", onBlur);
        removeEventListener("pointermove", onMove); removeEventListener("pointerup", onUp); removeEventListener("pointercancel", onCancel);
        root.innerHTML = ""; side.innerHTML = "";
      },
    };
  }

  return {create, align, cutAt};
})();
