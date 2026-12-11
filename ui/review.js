"use strict";
// Редактор расшифровки – один на вкладку «Правки» в окне программы (app.js) и страницу «– правки.html»
// в браузере (review_template.html). Рисует внутри root; звук, черновик и сохранение – у хозяина (host):
//   host.draft          – черновик прошлых правок {…данные, edits, when} или null
//   host.saveDraft(d)   – сохранить черновик (d = null – убрать)
//   host.play(a, b)     – проиграть запись с a по b секунд
//   host.onTime(cb)     – cb(секунда | null) по ходу звука: подсветить реплику
//   host.status(text)   – строка состояния
// Текст реплики правится как обычный текст; при выходе из него новый текст сопоставляется со старыми словами
// (align): у неизменённых слов время прежнее, новым – на месте заменённых или между соседями.
// Каждое действие – шаг отмены (Ctrl+Z / Ctrl+Y). Реплики не меняются на месте, а заменяются новыми:
// шаг отмены – копия списка реплик (ссылки) и говорящих, без копирования всех слов.
window.SaysoReview = (() => {
  const CONTOURS = ["подъём", "падение", "ровно", "?"];
  const UNDO = 200;   // шагов отмены
  const clone = o => JSON.parse(JSON.stringify(o));
  const ts = s => { s = Math.floor(s); return [s / 3600 | 0, (s % 3600) / 60 | 0, s % 60].map(v => String(v).padStart(2, "0")).join(":"); };
  const color = k => `var(--c${k % 8})`;
  const text = tr => tr.words.map(w => w.w).join("").trim();
  const tokens = s => s.split(/\s+/).filter(Boolean);
  const shown = tr => tr.words.map(w => w.w.trim()).join(" ");   // текст реплики, как он виден: слова через пробел
  const norm = s => s.replace(/\s+/g, " ").trim();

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
      let s, e, sure;
      if (i > ri) { s = old[ri].s; e = old[i - 1].e; sure = old[ri].sure; }
      else { s = out.length ? out[out.length - 1].e : from; e = i < n ? old[i].s : Math.max(to, s); }
      if (e < s) e = s;
      const step = (e - s) / k;
      for (let q = 0; q < k; q++) {
        const w = {w: " " + b[rj + q], s: +(s + step * q).toFixed(3), e: +(s + step * (q + 1)).toFixed(3)};
        if (sure === false) w.sure = false;
        out.push(w);
      }
    };
    while (i < n || j < m) {
      if (i < n && j < m && a[i] === b[j]) { flush(); out.push(old[i]); i++; j++; ri = i; rj = j; }
      else if (j < m && (i >= n || L[i][j + 1] >= L[i + 1][j])) j++;
      else i++;
    }
    flush();
    return out;
  }

  function create(root, base, host) {
    let data, edits = 0, cur = -1, undo = [], redo = [], rendering = false;
    let picked = new Set(), anchor = -1, drag = null;   // выделенные реплики (номера); карточка, которую тянут
    root.classList.add("rv");
    root.innerHTML = `<div class="rv-banner"></div><div class="rv-head"><div class="rv-speakers"></div><div class="rv-pickbar" hidden></div></div><div class="rv-turns"></div>`;
    const banner = root.querySelector(".rv-banner"), spkBox = root.querySelector(".rv-speakers"), box = root.querySelector(".rv-turns");
    const pickBar = root.querySelector(".rv-pickbar"), head = root.querySelector(".rv-head");
    // курсор в реплику (focus) – не под закреплённые карточки: отступ прокрутки по их высоте
    const padObs = new ResizeObserver(() => {
      if (!root.offsetParent) return;
      const sc = scroller(), el = sc === document.scrollingElement ? document.documentElement : sc;
      el.style.scrollPaddingTop = (parseFloat(getComputedStyle(head).top) || 0) + head.offsetHeight + 8 + "px";
    });
    padObs.observe(head);

    function load() {
      const d = host.draft;
      if (d && d.turns && d.speakers) {
        edits = d.edits || 0;
        data = clone(d); delete data.edits; delete data.when;
        banner.innerHTML = `<div class="banner">Подхвачены несохранённые правки${d.when ? " от " + d.when : ""}. «Сбросить правки» вернёт исходную расшифровку.</div>`;
      } else { data = clone(base); banner.innerHTML = ""; }
      undo = []; redo = [];
    }
    function persist() {
      edits++;
      host.saveDraft({...data, edits, when: new Date().toLocaleString("ru")});
      host.status(`правок: ${edits}, не сохранено`);
    }

    // ---------- изменения: каждое – шаг отмены
    const snap = () => ({turns: data.turns.slice(), speakers: clone(data.speakers)});
    // fn меняет data (реплики – заменой) и -> была ли правка; after – что сделать потом;
    // only – номер реплики: если число реплик то же, перерисовать только её (щелчок по другой не теряется)
    // keep – вместо перерисовки строки only (она остаётся как есть)
    function change(fn, after, only, keep) {
      const before = snap();
      if (!fn()) return;
      undo.push(before); if (undo.length > UNDO) undo.shift();
      redo = [];
      persist();
      if (data.turns.length !== before.turns.length) { picked.clear(); anchor = -1; }   // номера сдвинулись
      if (only != null && data.turns.length === before.turns.length) { renderSpeakers(); keep ? keep() : renderRow(only); }
      else sync(before);
      if (after) setTimeout(after);   // курсор – после того, как браузер уберёт прежний абзац (он сбросил бы фокус)
    }
    function step(from, to) {
      if (!from.length) return;
      to.push(snap());
      const s = from.pop(), before = {turns: data.turns, speakers: data.speakers};
      if (s.turns.length !== data.turns.length) { picked.clear(); anchor = -1; }
      data.turns = s.turns; data.speakers = s.speakers;
      persist(); sync(before);
    }
    const upd = (i, patch) => { data.turns[i] = {...data.turns[i], ...patch}; };

    function setText(i, txt) {   // новый текст реплики i; пустой – реплики нет. -> была ли правка
      const tr = data.turns[i];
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
    function splitAt(i, j) {   // реплика i – две: слова до j и с j
      const tr = data.turns[i];
      if (j <= 0 || j >= tr.words.length) return false;
      const a = tr.words.slice(0, j), b = tr.words.slice(j);
      data.turns.splice(i, 1,
        {...tr, words: a, end: a[a.length - 1].e, contour: "?", contour_fix: null, slope: null, end_semi: null},
        {...tr, words: b, start: b[0].s, contour: "?", contour_fix: null, slope: null, end_semi: null, semi: null, loud_z: null, pauses: 0, note: ""});
      return true;
    }
    function setSpeaker(list, k) {   // говорящий k у реплик list -> поменялось ли что-то
      let changed = false;
      list.forEach(i => { if (data.turns[i] && data.turns[i].spk !== k) { upd(i, {spk: k}); changed = true; } });
      return changed;
    }
    function mergeSpeakers(src, dst) {   // все реплики src – к dst, карточка src убирается
      if (src === dst || !data.speakers[src] || !data.speakers[dst]) return false;
      const to = k => { const x = k === src ? dst : k; return x > src ? x - 1 : x; };
      data.turns.forEach((tr, i) => { if (to(tr.spk) !== tr.spk) upd(i, {spk: to(tr.spk)}); });
      data.speakers.splice(src, 1);
      return true;
    }
    function mergeAt(i) {   // реплика i – к предыдущей (говорящий – от предыдущей)
      if (i <= 0 || i >= data.turns.length) return false;
      const a = data.turns[i - 1], b = data.turns[i];
      data.turns.splice(i - 1, 2, {...a, words: a.words.concat(b.words), end: b.end, contour: b.contour,
        contour_fix: b.contour_fix, slope: b.slope, end_semi: b.end_semi,
        pauses: (a.pauses || 0) + (b.pauses || 0) + 1, note: a.note || b.note});
      return true;
    }

    // ---------- отрисовка
    function renderSpeakers() {
      const total = {};
      data.turns.forEach(tr => total[tr.spk] = (total[tr.spk] || 0) + (tr.end - tr.start));
      spkBox.innerHTML = "";
      data.speakers.forEach((s, k) => {
        const d = document.createElement("div"); d.className = "spk"; d.dataset.k = k;
        d.title = "Перетащите на другого человека – все реплики перейдут к нему; на реплику – она перейдёт к этому человеку";
        d.innerHTML = `<span class="sw" style="background:${color(k)}">${k < 9 ? k + 1 : ""}</span><input>` +
          `<small>${ts(total[k] || 0)}${s.f0 ? ", " + s.f0 + " Гц" : ""}</small>` +
          (data.speakers.length > 1 ? `<button class="give" title="Все реплики – другому человеку">⇄</button>` : "");
        // тянут мышью сами, без встроенного drag-and-drop: в окне WebView2 он идёт через Windows и тормозит
        d.onmousedown = e => { if (e.button === 0 && !e.target.closest("input, button, select")) { e.preventDefault(); dragStart(k, e); } };
        const give = d.querySelector(".give");
        if (give) give.onclick = () => {   // ⇄ – список «кому отдать все реплики»
          const sel = document.createElement("select");
          sel.add(new Option("Все реплики →", ""));
          data.speakers.forEach((x, j) => { if (j !== k) sel.add(new Option(x.name, j)); });
          give.replaceWith(sel);
          sel.focus();
          sel.onchange = () => { if (sel.value !== "") mergeTo(k, +sel.value); };
          sel.onblur = () => { if (sel.isConnected) renderSpeakers(); };
        };
        const inp = d.querySelector("input");
        inp.value = s.name;
        inp.addEventListener("change", () => {
          const v = inp.value.trim() || `Спикер ${k + 1}`;
          if (v === data.speakers[k].name) { inp.value = v; return; }
          change(() => { data.speakers[k].name = v; return true; });   // имя – во всех списках реплик
        });
        spkBox.appendChild(d);
      });
      const add = document.createElement("button"); add.textContent = "+"; add.className = "add"; add.title = "Добавить человека";
      add.onclick = () => change(() => { data.speakers.push({name: `Спикер ${data.speakers.length + 1}`, f0: null}); return true; });
      spkBox.appendChild(add);
    }

    function mergeTo(src, dst) {   // все реплики src – к dst
      const from = data.speakers[src] && data.speakers[src].name, to = data.speakers[dst] && data.speakers[dst].name;
      change(() => mergeSpeakers(src, dst), () => host.status(`Реплики «${from}» → «${to}», номера спикеров обновлены`));
    }
    function giveTurns(list, k) {   // реплики list – человеку k
      const name = data.speakers[k].name, n = list.length;
      let done = false;
      change(() => (done = setSpeaker(list, k)), null, n === 1 ? list[0] : null);
      host.status(done ? `${n === 1 ? "Реплика" : `Реплики (${n})`} → «${name}»` : `${n === 1 ? "Реплика уже" : "Реплики уже"} у «${name}»`);
    }

    // ---------- перетаскивание карточки: на другую карточку – все реплики, на строку – эта реплика (или выделенные)
    function dragStart(k, e) {
      drag = {k, x: e.clientX, y: e.clientY, ghost: null, over: null};
      document.addEventListener("mousemove", dragMove);
      document.addEventListener("mouseup", dragEnd);
      window.addEventListener("blur", dragCancel);
    }
    function dragTarget(e) {
      const el = document.elementFromPoint(e.clientX, e.clientY);
      if (!el || !root.contains(el)) return null;
      const card = el.closest(".spk");
      if (card) return +card.dataset.k === drag.k ? null : card;
      const row = el.closest(".turn");
      return row && box.contains(row) ? row : null;
    }
    function dragLabel(t) {
      const name = data.speakers[drag.k].name;
      if (!t) return name;
      if (t.classList.contains("spk")) return `Все реплики «${name}» → «${data.speakers[+t.dataset.k].name}»`;
      const i = +t.dataset.i;
      return picked.has(i) && picked.size > 1 ? `Выделенные (${picked.size}) → «${name}»` : `Реплика → «${name}»`;
    }
    const dragCancel = () => dragEnd(null, true);
    function dragMove(e) {
      if (!drag) return;
      if (!(e.buttons & 1) || !data.speakers[drag.k]) return dragCancel();   // кнопку отпустили вне окна
      if (!drag.ghost) {
        if (Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) < 5) return;   // ещё щелчок, не перетаскивание
        const a = document.activeElement;
        if (a && a !== document.body && root.contains(a)) a.blur();   // недописанный текст – сохранить до правки
        if (!drag || !data.speakers[drag.k]) return;
        drag.ghost = document.createElement("div"); drag.ghost.className = "rv-ghost";
        drag.ghost.style.borderColor = color(drag.k);
        root.appendChild(drag.ghost); root.classList.add("dragging");
      }
      drag.ghost.style.left = e.clientX + 14 + "px"; drag.ghost.style.top = e.clientY + 10 + "px";
      const t = dragTarget(e);
      if (t !== drag.over || !drag.ghost.textContent) {
        if (drag.over) drag.over.classList.remove("drop");
        drag.over = t; if (t) t.classList.add("drop");
        drag.ghost.textContent = dragLabel(t);
        drag.ghost.classList.toggle("none", !t);
      }
    }
    function dragEnd(e, cancel) {
      document.removeEventListener("mousemove", dragMove);
      document.removeEventListener("mouseup", dragEnd);
      window.removeEventListener("blur", dragCancel);
      const d = drag; drag = null;
      if (!d || !d.ghost) return;   // просто щелчок по карточке
      d.ghost.remove(); root.classList.remove("dragging");
      if (d.over) d.over.classList.remove("drop");
      if (cancel || !d.over || !d.over.isConnected || !data.speakers[d.k]) return;
      if (d.over.classList.contains("spk")) return mergeTo(d.k, +d.over.dataset.k);
      const i = +d.over.dataset.i;
      giveTurns(picked.has(i) ? [...picked].filter(j => j < data.turns.length) : [i], d.k);
    }

    function spkSelect(tr, i) {
      const sel = document.createElement("select"); sel.className = "who";
      sel.add(new Option(data.speakers[tr.spk].name, tr.spk));   // остальные пункты – когда список откроют: строк много
      sel.style.borderColor = color(tr.spk);
      const fill = () => {
        if (sel.options.length > 1) return;
        sel.length = 0;
        data.speakers.forEach((s, k) => { const o = new Option(s.name, k); o.style.color = color(k); sel.add(o); });
        sel.add(new Option("+ новый человек", "new"));
        sel.value = data.turns[i].spk;
      };
      sel.addEventListener("mousedown", fill); sel.addEventListener("focus", fill); sel.addEventListener("keydown", fill);
      sel.onchange = () => {   // у выделенной реплики – всем выделенным
        const list = picked.has(i) ? [...picked] : [i];
        change(() => {
          if (sel.value === "new") data.speakers.push({name: `Спикер ${data.speakers.length + 1}`, f0: null});
          return setSpeaker(list, sel.value === "new" ? data.speakers.length - 1 : +sel.value);
        }, null, sel.value === "new" || list.length > 1 ? null : i);   // новый человек – во всех списках
      };
      return sel;
    }

    function contourSelect(tr, i) {
      const sel = document.createElement("select");
      CONTOURS.forEach(c => sel.add(new Option(c, c)));
      sel.value = tr.contour_fix || tr.contour || "?";
      if (tr.contour_fix && tr.contour_fix !== tr.contour) sel.className = "fixed";
      sel.title = "Что услышал алгоритм: " + (tr.contour || "?") + (tr.slope != null ? `, наклон ${tr.slope} пт/с` : "");
      sel.onchange = () => change(() => { upd(i, {contour_fix: sel.value === tr.contour ? null : sel.value}); return true; }, null, i);
      return sel;
    }

    function wordsEl(tr) {   // текст реплики: правится целиком, слова – отдельные span (подсветка, «неуверенные»)
      const el = document.createElement("div"); el.className = "words";
      try { el.contentEditable = "plaintext-only"; } catch (e) { el.contentEditable = "true"; }
      el.spellcheck = false;
      tr.words.forEach((w, j) => {
        if (j) el.appendChild(document.createTextNode(" "));
        const sp = document.createElement("span"); sp.className = "w" + (w.sure === false ? " unsure" : "");
        sp.textContent = w.w.trim();
        el.appendChild(sp);
      });
      el._tr = tr;
      const at = () => data.turns.indexOf(el._tr);   // номер реплики сейчас (после других правок мог сдвинуться)
      el.addEventListener("focusout", e => {
        if (rendering) return;
        const i = at();
        if (i < 0) return;
        // фокус ушёл на кнопку, список или другой текст: строку не перерисовывать – щелчок по ним не потеряется
        if (e.relatedTarget) change(() => setText(i, el.textContent), null, i, () => { el._tr = data.turns[i]; });
        else change(() => setText(i, el.textContent), null, i);
      });
      el.addEventListener("keydown", e => {
        const i = at();
        if (i < 0) return;
        if (e.key === "Escape") { e.preventDefault(); rendering = true; el.blur(); rendering = false; renderTurns(); return; }
        if (e.key === "Enter") {   // разрезать перед словом у курсора (курсор внутри слова – после него)
          e.preventDefault();
          if (e.isComposing) return;
          const before = tokens(caretText(el)).length, n = data.turns.length;
          let cut = false;
          change(() => {
            const edited = setText(i, el.textContent);
            if (data.turns.length < n) return true;   // реплику стёрли – резать нечего
            cut = splitAt(i, before);
            return edited || cut;
          }, () => cut && focusTurn(i + 1, 0), cut ? null : i);
          if (!cut) el.blur();
          return;
        }
        const sel = getSelection();
        if (!sel.isCollapsed) return;
        if (e.key === "Backspace" && i > 0 && caretText(el).length === 0) {   // в начале – слить с предыдущей
          e.preventDefault();
          const at0 = shown(data.turns[i - 1]).length + 1;
          const n = data.turns.length;
          change(() => { setText(i, el.textContent); return data.turns.length < n || mergeAt(i); }, () => focusTurn(i - 1, at0));
        } else if (e.key === "Delete" && i < data.turns.length - 1 && caretText(el).length === el.textContent.length) {
          e.preventDefault();   // в конце – слить со следующей
          const at0 = norm(el.textContent).length + 1;
          const n = data.turns.length;
          change(() => { setText(i, el.textContent); return data.turns.length < n || mergeAt(i + 1); }, () => focusTurn(i, at0));
        }
      });
      return el;
    }
    function caretText(el) {   // текст реплики до курсора
      const sel = getSelection();
      if (!sel.rangeCount || !el.contains(sel.anchorNode)) return "";
      const r = document.createRange();
      r.selectNodeContents(el); r.setEnd(sel.anchorNode, sel.anchorOffset);
      return r.toString();
    }
    function focusTurn(i, pos) {   // курсор в реплику i на символ pos
      const el = box.querySelector(`.turn[data-i="${i}"] .words`);
      if (!el) return;
      el.focus();
      const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      let node, left = pos;
      while ((node = walk.nextNode())) {
        if (left <= node.length) { getSelection().collapse(node, left); return; }
        left -= node.length;
      }
      getSelection().selectAllChildren(el); getSelection().collapseToEnd();
    }

    function scroller() {   // что прокручивается: колонка вкладки в окне, страница в браузере
      for (let el = root.parentElement; el && el !== document.body; el = el.parentElement)
        if (/auto|scroll/.test(getComputedStyle(el).overflowY)) return el;
      return document.scrollingElement;
    }
    function viewTop(sc) {   // верх видимой части списка: под закреплёнными карточками
      return Math.max(sc === document.scrollingElement ? 0 : sc.getBoundingClientRect().top, head.getBoundingClientRect().bottom);
    }
    function renderTurns() {
      // строки за экраном браузер не раскладывает (высота – примерная): после перерисовки – та же реплика на том же месте
      const sc = root.offsetParent && scroller(), top = sc ? viewTop(sc) : 0;
      let pin = null, off = 0;
      if (sc) {
        const x = box.getBoundingClientRect().left + 40, el = document.elementFromPoint(x, top + 2), row = el && el.closest(".turn");
        if (row && box.contains(row)) { pin = row; off = row.getBoundingClientRect().top - top; }
      }
      rendering = true;
      box.innerHTML = "";
      rendering = false;
      data.turns.forEach((tr, i) => box.appendChild(rowEl(tr, i)));
      if (!pin) return;
      let i = data.turns.indexOf(pin._tr);   // эту реплику могли удалить или слить – тогда соседняя
      if (i < 0) i = Math.min(+pin.dataset.i, data.turns.length - 1);
      const row = box.children[i];
      if (row) sc.scrollTop += row.getBoundingClientRect().top - top - off;
    }
    function renderRow(i) {   // только реплика i (число реплик не менялось)
      const old = box.children[i];
      if (!old) return;
      rendering = true;
      old.replaceWith(rowEl(data.turns[i], i));
      rendering = false;
    }
    function rowEl(tr, i) {
      {
        const row = document.createElement("div");
        row.className = "turn" + (tr.note ? " flag" : "") + (i === cur ? " playing" : "") + (picked.has(i) ? " sel" : "");
        row.addEventListener("mousedown", e => {   // Shift/Ctrl-щелчок – выделение реплик, а не текста
          if ((e.shiftKey || e.ctrlKey || e.metaKey) && !e.target.closest(".words, select, input")) e.preventDefault();
        });
        row.addEventListener("click", e => {   // щелчок по строке (не по тексту и кнопкам) – выделить
          if (e.target.closest(".words, select, button, input, .meta")) return;
          pick(i, e.shiftKey ? "range" : e.ctrlKey || e.metaKey ? "toggle" : "one");
        });
        row.style.borderLeftColor = color(tr.spk); row.dataset.i = i; row._tr = tr;
        const ck = document.createElement("input"); ck.type = "checkbox"; ck.className = "pick"; ck.checked = picked.has(i);
        ck.title = "Выделить (Shift – подряд)";
        ck.onclick = e => pick(i, e.shiftKey ? "range" : "toggle");
        row.appendChild(ck);
        const t = document.createElement("button"); t.className = "tm"; t.textContent = ts(tr.start); t.onclick = () => play(i);
        row.appendChild(t);
        row.appendChild(spkSelect(tr, i));
        row.appendChild(contourSelect(tr, i));
        const wd = document.createElement("div");
        wd.appendChild(wordsEl(tr));
        const m = [];
        if (tr.semi != null) m.push(`высота ${tr.semi > 0 ? "+" : ""}${tr.semi} пт`);
        if (tr.loud_z != null) m.push(`громкость z ${tr.loud_z > 0 ? "+" : ""}${tr.loud_z}`);
        if (tr.pauses) m.push(`пауз ${tr.pauses}`);
        if (tr.note) m.push(tr.note);
        if (m.length) { const meta = document.createElement("div"); meta.className = "meta"; meta.textContent = m.join(", "); wd.appendChild(meta); }
        row.appendChild(wd);
        const ops = document.createElement("div"); ops.className = "ops";
        const mk = (label, title, fn) => { const b = document.createElement("button"); b.textContent = label; b.title = title; b.onclick = fn; ops.appendChild(b); };
        if (i > 0) mk("⤒", "Слить с предыдущей репликой (говорящий остаётся от предыдущей)", () => change(() => mergeAt(i)));
        mk("⚑", "Пометить: нужно проверить", () => change(() => { upd(i, {note: tr.note ? "" : "проверить"}); return true; }, null, i));
        mk("✕", "Удалить реплику (шум, не речь)", () => change(() => { data.turns.splice(i, 1); return true; }));
        row.appendChild(ops);
        return row;
      }
    }
    function renderAll() { renderSpeakers(); renderTurns(); showPicked(); }
    function sync(before) {   // перерисовать только то, что поменялось с before {turns, speakers}
      renderSpeakers();
      if (before.turns.length !== data.turns.length) renderTurns();
      else {
        // реплики не меняют, а заменяют; строка, которую не перерисовали после правки текста, – тоже устарела
        data.turns.forEach((tr, i) => { const r = box.children[i]; if (!r || r._tr !== tr) renderRow(i); });
        const bs = before.speakers;
        if (bs.length !== data.speakers.length || bs.some((s, k) => s.name !== data.speakers[k].name))
          box.querySelectorAll("select.who").forEach(sel => {   // имена людей – в списках прежних строк
            const k = data.turns[+sel.closest(".turn").dataset.i].spk;
            sel.length = 0; sel.add(new Option(data.speakers[k].name, k));
          });
      }
      showPicked();
    }

    // ---------- выделение реплик: щелчок – одна, Ctrl – добавить, Shift – подряд; цифра – говорящий, Esc – снять
    function pick(i, how) {
      if (how === "range" && anchor >= 0) {
        const [a, b] = anchor < i ? [anchor, i] : [i, anchor];
        for (let k = a; k <= b; k++) picked.add(k);
      } else if (how === "toggle") picked.has(i) ? picked.delete(i) : picked.add(i);
      else picked = picked.size === 1 && picked.has(i) ? new Set() : new Set([i]);
      if (how !== "range" || anchor < 0) anchor = i;
      showPicked();
    }
    function showPicked() {
      box.querySelectorAll(".turn").forEach(r => {
        const on = picked.has(+r.dataset.i);
        r.classList.toggle("sel", on);
        const ck = r.querySelector(".pick"); if (ck) ck.checked = on;
      });
      pickBar.hidden = !picked.size;
      if (!picked.size) return;
      // полоса над репликами: кому отдать выделенные (цифра 1–9 – то же с клавиатуры)
      pickBar.innerHTML = `<span>Выделено: ${picked.size}</span>` + data.speakers.map((x, k) =>
        `<button data-k="${k}" style="border-color:${color(k)}">${k < 9 ? `<b>${k + 1}</b> ` : ""}${x.name.replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`)}</button>`).join("")
        + `<button class="off">Снять</button>`;
      pickBar.querySelectorAll("[data-k]").forEach(b => b.onclick = () => {
        const list = [...picked].filter(i => i < data.turns.length);
        if (list.length) giveTurns(list, +b.dataset.k);
      });
      pickBar.querySelector(".off").onclick = () => { picked.clear(); anchor = -1; showPicked(); };
    }

    // ---------- звук
    function mark(i) {   // подсветить реплику, которая звучит
      if (i === cur) return;
      cur = i;
      box.querySelectorAll(".turn.playing").forEach(r => r.classList.remove("playing"));
      const row = box.querySelector(`.turn[data-i="${i}"]`); if (row) row.classList.add("playing");
      return row;
    }
    function play(i) {   // и выделить её: послушал – цифра назначает говорящего
      const tr = data.turns[i];
      picked = new Set([i]); anchor = i; showPicked();
      host.play(Math.max(0, tr.start - 0.1), tr.end + 0.15);
      const row = mark(i) || box.querySelector(`.turn[data-i="${i}"]`);
      if (row) row.scrollIntoView({block: "center", behavior: "smooth"});
    }
    host.onTime(t => {
      if (t == null) return;
      const inside = tr => tr && t >= tr.start && t <= tr.end + 0.3;
      if (inside(data.turns[cur])) return;   // реплики перекрываются: подсвечена та, что выбрали
      const i = data.turns.findIndex(inside);
      if (i >= 0) mark(i);
    });

    // ---------- отмена: Ctrl+Z / Ctrl+Y (Ctrl+Shift+Z); в тексте, который ещё правят, – отмена набора
    function onKey(e) {
      if (!root.offsetParent) return;   // вкладка не видна – не её клавиши
      if (drag) {   // тянут карточку: Esc – отмена, остальное (отмена правки, цифры) – после
        if (e.key === "Escape") { e.preventDefault(); dragEnd(null, true); }
        return;
      }
      const t0 = e.target, typing = t0.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t0.tagName);
      if (!typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const n = /^(Digit|Numpad)([1-9])$/.exec(e.code);
        if (n && e.key === n[2] && +n[2] <= data.speakers.length) {   // цифра (и NumLock включён) – говорящий выделенных
          const list = [...picked].filter(i => i < data.turns.length);
          if (!list.length) return;
          e.preventDefault();
          giveTurns(list, +n[2] - 1);
          return;
        }
        if (e.key === "Escape" && picked.size) { picked.clear(); showPicked(); return; }
      }
      if (!(e.ctrlKey || e.metaKey)) return;
      const back = e.code === "KeyZ" && !e.shiftKey, fwd = e.code === "KeyY" || (e.code === "KeyZ" && e.shiftKey);
      if (!back && !fwd) return;
      const t = e.target, el = t.closest && t.closest(".words");
      if (el && root.contains(el)) {
        const i = data.turns.indexOf(el._tr);
        if (i >= 0 && norm(el.textContent) !== shown(data.turns[i])) return;   // набор – браузер сам
        rendering = true; el.blur(); rendering = false;
      } else if (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)) return;   // своя отмена у поля
      e.preventDefault();
      back ? step(undo, redo) : step(redo, undo);
    }
    document.addEventListener("keydown", onKey);

    function speakersTxt() {
      const total = {};
      data.turns.forEach(tr => total[tr.spk] = (total[tr.spk] || 0) + (tr.end - tr.start));
      const lines = ["# " + data.title, ""];
      Object.keys(total).map(Number).sort((a, b) => a - b).forEach(k => {
        const s = data.speakers[k]; lines.push(`- ${s.name}: ${ts(total[k])} речи${s.f0 ? ", голос " + s.f0 + " Гц" : ""}`);
      });
      lines.push("");
      data.turns.forEach(tr => lines.push(`[${ts(tr.start)}] ${data.speakers[tr.spk].name}: ${text(tr)}`));
      return lines.join("\n") + "\n";
    }

    load();
    renderAll();
    if (edits) host.status(`правок: ${edits}, не сохранено`);

    return {
      get edits() { return edits; },
      get title() { return data.title; },
      stem: () => data.stem || (data.media || data.title).replace(/\.[^.]+$/, ""),
      // для «Сохранить»: данные с отметкой времени и числом правок (текст в фокусе сначала дописывается)
      payload() { if (root.contains(document.activeElement)) document.activeElement.blur(); return {...clone(data), saved: new Date().toISOString(), edits}; },
      speakersTxt,
      reset() { host.saveDraft(null); host.draft = null; edits = 0; cur = -1; picked.clear(); anchor = -1; load(); renderAll(); host.status(""); },
      keepDraft() { host.saveDraft({...data, edits, when: new Date().toLocaleString("ru")}); },   // черновик – как сейчас
      // тёзки: «другой человек» получает новое имя; saved – оно уже в файле правок (окно программы)
      rename(answers, saved = false) {
        const fix = speakers => speakers.forEach(s => { if (answers[s.name]) s.name = answers[s.name]; });
        fix(data.speakers);
        [...undo, ...redo].forEach(x => fix(x.speakers));   // отмена не вернёт прежнее имя
        if (!saved) persist();
        renderAll();
      },
      destroy() { dragEnd(null, true); padObs.disconnect(); document.removeEventListener("keydown", onKey); root.innerHTML = ""; },
    };
  }
  return {create, align};
})();
