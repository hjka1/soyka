"use strict";
// Редактор расшифровки – один на вкладку «Правки» в окне программы (app.js) и страницу «– правки.html»
// в браузере (review_template.html). Рисует внутри root; звук, черновик и сохранение – у хозяина (host):
//   host.draft          – черновик прошлых правок {…данные, edits, when} или null
//   host.saveDraft(d)   – сохранить черновик (d = null – убрать)
//   host.play(a, b)     – проиграть запись с a по b секунд
//   host.onTime(cb)     – cb(секунда | null) по ходу звука: подсветить реплику
//   host.status(text)   – строка состояния
window.SaysoReview = (() => {
  const CONTOURS = ["подъём", "падение", "ровно", "?"];
  const clone = o => JSON.parse(JSON.stringify(o));
  const ts = s => { s = Math.floor(s); return [s / 3600 | 0, (s % 3600) / 60 | 0, s % 60].map(v => String(v).padStart(2, "0")).join(":"); };
  const color = k => `var(--c${k % 8})`;
  const text = tr => tr.words.map(w => w.w).join("").trim();

  function create(root, base, host) {
    let data, edits = 0, cur = -1;
    root.classList.add("rv");
    root.innerHTML = `<div class="rv-banner"></div><div class="rv-speakers"></div><div class="rv-turns"></div>`;
    const banner = root.querySelector(".rv-banner"), spkBox = root.querySelector(".rv-speakers"), box = root.querySelector(".rv-turns");

    function load() {
      const d = host.draft;
      if (d && d.turns && d.speakers) {
        edits = d.edits || 0;
        data = clone(d); delete data.edits; delete data.when;
        banner.innerHTML = `<div class="banner">Подхвачены несохранённые правки${d.when ? " от " + d.when : ""}. «Сбросить правки» вернёт исходную расшифровку.</div>`;
      } else { data = clone(base); banner.innerHTML = ""; }
    }
    function persist() {
      edits++;
      host.saveDraft({...data, edits, when: new Date().toLocaleString("ru")});
      host.status(`правок: ${edits}, не сохранено`);
    }

    function renderSpeakers() {
      const total = {};
      data.turns.forEach(tr => total[tr.spk] = (total[tr.spk] || 0) + (tr.end - tr.start));
      spkBox.innerHTML = "";
      data.speakers.forEach((s, k) => {
        const d = document.createElement("div"); d.className = "spk";
        d.innerHTML = `<span class="sw" style="background:${color(k)}"></span><input>` +
          `<small>${ts(total[k] || 0)}${s.f0 ? ", " + s.f0 + " Гц" : ""}</small>`;
        const inp = d.querySelector("input");
        inp.value = s.name;
        inp.addEventListener("change", () => { s.name = inp.value.trim() || `Спикер ${k + 1}`; inp.value = s.name; persist(); renderTurns(); });
        spkBox.appendChild(d);
      });
      const add = document.createElement("button"); add.textContent = "+ человек";
      add.onclick = () => { data.speakers.push({name: `Спикер ${data.speakers.length + 1}`, f0: null}); persist(); renderAll(); };
      spkBox.appendChild(add);
    }

    function spkSelect(tr) {
      const sel = document.createElement("select");
      data.speakers.forEach((s, k) => { const o = new Option(s.name, k); o.style.color = color(k); sel.add(o); });
      sel.add(new Option("+ новый человек", "new"));
      sel.value = tr.spk;
      sel.style.borderColor = color(tr.spk);
      sel.onchange = () => {
        if (sel.value === "new") { data.speakers.push({name: `Спикер ${data.speakers.length + 1}`, f0: null}); tr.spk = data.speakers.length - 1; }
        else tr.spk = +sel.value;
        persist(); renderAll();
      };
      return sel;
    }

    function contourSelect(tr) {
      const sel = document.createElement("select");
      CONTOURS.forEach(c => sel.add(new Option(c, c)));
      sel.value = tr.contour_fix || tr.contour || "?";
      if (tr.contour_fix && tr.contour_fix !== tr.contour) sel.className = "fixed";
      sel.title = "Что услышал алгоритм: " + (tr.contour || "?") + (tr.slope != null ? `, наклон ${tr.slope} пт/с` : "");
      sel.onchange = () => { tr.contour_fix = sel.value === tr.contour ? null : sel.value; persist(); renderTurns(); };
      return sel;
    }

    function renderTurns() {
      box.innerHTML = "";
      data.turns.forEach((tr, i) => {
        const row = document.createElement("div"); row.className = "turn" + (tr.note ? " flag" : "") + (i === cur ? " playing" : "");
        row.style.borderLeftColor = color(tr.spk); row.dataset.i = i;
        const t = document.createElement("button"); t.className = "tm"; t.textContent = ts(tr.start); t.onclick = () => play(i);
        row.appendChild(t);
        row.appendChild(spkSelect(tr));
        row.appendChild(contourSelect(tr));
        const wd = document.createElement("div");
        const words = document.createElement("div"); words.className = "words";
        tr.words.forEach((w, j) => {
          const sp = document.createElement("span"); sp.className = "w" + (w.sure === false ? " unsure" : "");
          sp.contentEditable = "true"; sp.spellcheck = false; sp.textContent = w.w.trim();
          sp.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); sp.blur(); } });
          sp.addEventListener("blur", () => {
            const v = sp.textContent.trim();
            if (v === w.w.trim()) return;
            if (!v) { tr.words.splice(j, 1); if (!tr.words.length) data.turns.splice(i, 1); persist(); renderAll(); return; }
            w.w = " " + v; persist();
          });
          sp.addEventListener("contextmenu", e => { e.preventDefault(); if (j > 0) split(i, j); });
          words.appendChild(sp); words.appendChild(document.createTextNode(" "));
        });
        wd.appendChild(words);
        const m = [];
        if (tr.semi != null) m.push(`высота ${tr.semi > 0 ? "+" : ""}${tr.semi} пт`);
        if (tr.loud_z != null) m.push(`громкость z ${tr.loud_z > 0 ? "+" : ""}${tr.loud_z}`);
        if (tr.pauses) m.push(`пауз ${tr.pauses}`);
        if (tr.note) m.push(tr.note);
        if (m.length) { const meta = document.createElement("div"); meta.className = "meta"; meta.textContent = m.join(", "); wd.appendChild(meta); }
        row.appendChild(wd);
        const ops = document.createElement("div"); ops.className = "ops";
        const mk = (label, title, fn) => { const b = document.createElement("button"); b.textContent = label; b.title = title; b.onclick = fn; ops.appendChild(b); };
        if (i > 0) mk("⤒", "Слить с предыдущей репликой (говорящий остаётся от предыдущей)", () => merge(i));
        mk("⚑", "Пометить: нужно проверить", () => { tr.note = tr.note ? "" : "проверить"; persist(); renderTurns(); });
        mk("✕", "Удалить реплику (шум, не речь)", () => { data.turns.splice(i, 1); persist(); renderAll(); });
        row.appendChild(ops);
        box.appendChild(row);
      });
    }
    function renderAll() { renderSpeakers(); renderTurns(); }

    function split(i, j) {
      const tr = data.turns[i];
      const nt = {...clone(tr), words: tr.words.slice(j), start: tr.words[j].s, contour: "?", contour_fix: null, slope: null, end_semi: null, semi: null, loud_z: null, pauses: 0, note: ""};
      tr.words = tr.words.slice(0, j); tr.end = tr.words[tr.words.length - 1].e;
      tr.contour = "?"; tr.contour_fix = null; tr.slope = null; tr.end_semi = null;
      data.turns.splice(i + 1, 0, nt);
      persist(); renderAll();
    }
    function merge(i) {
      const a = data.turns[i - 1], b = data.turns[i];
      a.words = a.words.concat(b.words); a.end = b.end;
      a.contour = b.contour; a.contour_fix = b.contour_fix; a.slope = b.slope; a.end_semi = b.end_semi;
      a.pauses = (a.pauses || 0) + (b.pauses || 0) + 1; a.note = a.note || b.note;
      data.turns.splice(i, 1);
      persist(); renderAll();
    }

    function mark(i) {   // подсветить реплику, которая звучит
      if (i === cur) return;
      cur = i;
      box.querySelectorAll(".turn.playing").forEach(r => r.classList.remove("playing"));
      const row = box.querySelector(`.turn[data-i="${i}"]`); if (row) row.classList.add("playing");
      return row;
    }
    function play(i) {
      const tr = data.turns[i];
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
      // для «Сохранить»: данные с отметкой времени и числом правок (слово в фокусе сначала дописывается)
      payload() { if (root.contains(document.activeElement)) document.activeElement.blur(); return {...clone(data), saved: new Date().toISOString(), edits}; },
      speakersTxt,
      reset() { host.saveDraft(null); host.draft = null; edits = 0; cur = -1; load(); renderAll(); host.status(""); },
      keepDraft() { host.saveDraft({...data, edits, when: new Date().toLocaleString("ru")}); },   // черновик – как сейчас
      // тёзки: «другой человек» получает новое имя; saved – оно уже в файле правок (окно программы)
      rename(answers, saved = false) {
        data.speakers.forEach(s => { if (answers[s.name]) s.name = answers[s.name]; });
        if (!saved) persist();
        renderAll();
      },
    };
  }
  return {create};
})();
