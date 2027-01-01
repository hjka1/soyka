/* Копия из .claude/skills/soyka-ui, править там: scripts/build_library.py */
// soyka-ui: поведение элементов без библиотек. Списки, меню, вкладки, подсказки, сообщения, вопрос, движение.
const soykaUI = (() => {
  const words = { done: "Готово", undo: "Вернуть", close: "Закрыть", cancel: "Отмена" };   // свои надписи: программа на другом языке их меняет
  // иконка целиком внутри страницы, а не <use>: её части двигает CSS
  const icon = (n, cls = "") => `<svg class="s-ic i-${n} ${cls}" viewBox="0 0 24 24" aria-hidden="true">${document.getElementById("i-" + n).innerHTML}</svg>`;
  const el = (tag, cls, html = "") => { const e = document.createElement(tag); e.className = cls; e.innerHTML = html; return e; };
  const esc = s => String(s).replace(/[&<>\x22]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  // тема своя только внутри вложенного [data-theme]; иначе наследуется от страницы и меняется вместе с ней
  const tone = from => { const h = from && from.closest("[data-theme]"); return h && h !== document.documentElement ? h.dataset.theme : ""; };
  const paint = (e, from) => { if (tone(from)) e.dataset.theme = tone(from); };
  // открытое окно закрывает всю страницу: список, подсказку и сообщение класть в него и поднимать поверх
  const raise = (e, host) => { (host || document.body).append(e); if (host) { e.popover = "manual"; e.showPopover(); } else e.removeAttribute("popover"); };
  const fade = (e, ms) => { e.classList.add("out"); setTimeout(() => e.remove(), ms); };

  // ---- движение: Web Animations с пружинами из CSS
  // «меньше движения» – по настройке программы или по выключенным эффектам Windows: остаются короткие проявления
  const media = matchMedia("(prefers-reduced-motion: reduce)"), page = document.documentElement, calm = { get matches() { return page.dataset.motion === "less"; } };
  let wish = false;
  const less = (v = wish) => { wish = v; page.dataset.motion = wish || media.matches ? "less" : "full"; };
  media.addEventListener("change", () => less()); less();
  const ease = n => getComputedStyle(page).getPropertyValue("--" + n).trim();
  const move = (e, frames, o) => {
    if (calm.matches) { const op = frames.opacity; frames = op ? { opacity: op } : frames; o = { ...o, delay: 0, easing: "ease-out", duration: op ? Math.min(o.duration, 150) : 1 }; }
    return e.animate(frames, { fill: "backwards", ...o });
  };

  // ---- пружины Motion (ui/motion.js): помнят скорость, поэтому передумать можно на полпути. Нет Motion или «меньше движения» – кривые CSS
  const springy = () => !!window.Motion && !calm.matches, spring = (d = .34, b = 0) => ({ type: "spring", visualDuration: d, bounce: b });
  // сдвиг элемента от его места в раскладке, по вертикали
  const shifts = new WeakMap();
  function shift(e) { let s = shifts.get(e); if (!s) { s = Motion.motionValue(0); s.on("change", v => { e.style.transform = v ? `translateY(${v}px)` : ""; }); shifts.set(e, s); } return s; }
  const shiftOf = e => shifts.has(e) ? shifts.get(e).get() : 0;
  function hold(e, y) { if (window.Motion) { shift(e).stop(); shift(e).jump(y); } e.style.transform = y ? `translateY(${y}px)` : ""; }   // под рукой: ровно за указателем
  function settle(e, from, v) {   // элемент уже стоит на новом месте, а виден в from от него: доехать; v – скорость, с которой отпустили
    if (springy()) { const s = shift(e), speed = v ?? s.getVelocity(); s.stop(); s.jump(from); Motion.animate(s, 0, { ...spring(.36, v ? .18 : 0), velocity: speed }); return; }
    if (shifts.has(e)) shifts.get(e).stop(); e.style.transform = ""; e.getAnimations().filter(a => a.id === "settle").forEach(a => a.cancel());
    if (from && !calm.matches) move(e, { transform: [`translateY(${from}px)`, "none"] }, { id: "settle", duration: 350, easing: ease("spring") });
  }
  // скорость указателя за последние 80 мс, точек в секунду
  const track = () => { const h = []; return {
    add(e) { h.push([performance.now(), e.clientX, e.clientY]); while (h.length > 2 && h.at(-1)[0] - h[0][0] > 80) h.shift(); },
    get() { const a = h[0], b = h.at(-1); if (!a || b[0] - a[0] < 8 || performance.now() - b[0] > 60) return [0, 0]; const k = 1000 / (b[0] - a[0]); return [(b[1] - a[1]) * k, (b[2] - a[2]) * k]; } }; };
  // плашка в руке: отпустили – летит с той же скоростью в цель и гаснет. at – где она сейчас, to – куда (прямоугольник), hit – попали ли
  function toss(e, at, to, [vx, vy], hit) {
    if (!springy()) { e.remove(); return; }
    const x = Motion.motionValue(at[0]), y = Motion.motionValue(at[1]), k = Motion.motionValue(1), put = () => { e.style.transform = `translate(${x.get()}px,${y.get()}px) scale(${k.get()})`; }, o = spring(hit ? .26 : .34, hit ? 0 : .12);
    e.style.transformOrigin = "20px 50%"; [x, y, k].forEach(m => m.on("change", put));
    Motion.animate(x, to.left + to.width / 2 - 20, { ...o, velocity: vx }); Motion.animate(y, to.top + to.height / 2 - 20, { ...o, velocity: vy }); Motion.animate(k, hit ? .35 : .6, o);
    e.animate({ opacity: [1, 1, 0] }, { duration: 300, fill: "forwards" }).finished.then(() => e.remove());
  }

  // смена темы: новая открывается кругом от места нажатия, с клавиатуры – от середины кнопки
  // прежний круг останавливать до новой волны обязательно: иначе Chromium 158 зависает намертво
  let wave = null;
  const cutWave = async () => { const w = wave; if (!w) return; wave = null; if (w.circle) w.circle.cancel(); w.t.skipTransition(); await w.t.finished.catch(() => {}); };
  async function theme(change, ev) {
    if (!document.startViewTransition) return change();
    await cutWave();
    const b = ev && ev.target && ev.target.closest && ev.target.closest("button") || null, r = b && b.getBoundingClientRect();
    const [x, y] = ev && ev.detail ? [ev.clientX, ev.clientY] : r ? [r.left + r.width / 2, r.top + r.height / 2] : [innerWidth / 2, 0];
    const root = document.documentElement; root.classList.add("s-theming");
    const t = document.startViewTransition(change), w = wave = { t }, clear = () => requestAnimationFrame(() => root.classList.remove("s-theming"));
    // пока идёт волна, страница не получает нажатий: обрываем волну и передаём нажатие тому, что под указателем
    const cut = e => {
      if (e.target !== root) return; e.stopPropagation();
      cutWave().then(() => setTimeout(() => { const q = document.elementFromPoint(e.clientX, e.clientY), k = q && q.closest("button,input,a"); if (k) k.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, detail: 1, clientX: e.clientX, clientY: e.clientY })); }, 50));
    };
    addEventListener("click", cut, true);
    try {
      await t.ready; if (wave !== w) return;
      const R = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
      const top = { pseudoElement: "::view-transition-new(root)" };
      w.circle = calm.matches ? root.animate({ opacity: [0, 1] }, { duration: 200, easing: "ease-out", ...top }) : root.animate({ clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${R}px at ${x}px ${y}px)`] }, { duration: 600, easing: ease("ease-wave"), ...top });
      clear(); await t.finished;
    } catch {} // нажали ещё раз: прежняя волна обрывается, тема уже стоит
    finally { clear(); removeEventListener("click", cut, true); if (wave === w) wave = null; }
  }

  // волна на главной и опасной кнопке от места нажатия
  document.addEventListener("pointerdown", e => {
    const b = e.target.closest && e.target.closest(".s-btn.primary,.s-btn.danger"); if (!b || b.disabled || e.button || calm.matches) return;
    const r = b.getBoundingClientRect(), i = el("i", "s-rip"), x = e.clientX - r.left, y = e.clientY - r.top;
    i.style.left = x - b.clientLeft + "px"; i.style.top = y - b.clientTop + "px"; b.append(i);
    const k = Math.hypot(Math.max(x, r.width - x), Math.max(y, r.height - y)) / 10;
    move(i, { transform: ["scale(0)", `scale(${k})`], opacity: [.35, 0] }, { duration: 600, easing: "ease-out" }).finished.finally(() => i.remove());
  });

  // смена иконки в кнопке: старая уходит с поворотом, новая выскакивает
  function swap(btn, name, cls = "") {
    const was = btn.querySelector(".s-ic:not(.was)"); if (!was || was.classList.contains("i-" + name)) return;
    btn.querySelectorAll(".was").forEach(x => x.remove());
    if (getComputedStyle(btn).position === "static") btn.style.position = "relative";
    was.insertAdjacentHTML("afterend", icon(name, cls)); const now = was.nextElementSibling;
    const a = now.getBoundingClientRect(), b = btn.getBoundingClientRect();
    was.classList.add("was"); was.style.position = "absolute"; was.remove(); btn.append(was);
    const c = now.getBoundingClientRect(), k = btn.offsetWidth / b.width || 1;
    was.style.left = (c.left - b.left) * k - btn.clientLeft + "px"; was.style.top = (c.top - b.top) * k - btn.clientTop + "px";
    move(was, { transform: ["none", "rotate(90deg) scale(.4)"], opacity: [1, 0] }, { duration: 150, easing: ease("ease-out") }).finished.finally(() => was.remove());
    move(now, { transform: ["rotate(-90deg) scale(.4)", "none"] }, { duration: 400, easing: ease("spring-pop") });
    move(now, { opacity: [0, 1] }, { duration: 120 });
  }

  // цифры перелистываются: меняются только те знаки, что изменились
  function roll(box, text) {
    text = String(text); if (box.dataset.v === text) return;
    const was = box.dataset.v || "", up = parseFloat(text.replace(/[^\d]/g, "")) >= parseFloat(was.replace(/[^\d]/g, "") || 0);
    if (!box.classList.contains("s-roll") || was.length !== text.length) {
      box.classList.add("s-roll"); const old = [...was], d = text.length - old.length;
      box.innerHTML = [...text].map((c, i) => `<span><b>${esc(old[i - d] || "")}</b></span>`).join("");
    }
    box.dataset.v = text;
    [...box.children].forEach((s, i) => {
      const olds = [...s.children], cur = olds[0], c = text[i]; if (cur.textContent === c) return;
      olds.slice(1).forEach(x => x.remove()); s.getAnimations({ subtree: true }).forEach(a => a.cancel());
      const prev = cur.textContent; cur.textContent = c; if (!/\d/.test(prev)) return;
      const o = el("b", "", esc(prev)); o.setAttribute("aria-hidden", "true"); s.append(o);
      const k = up ? 1 : -1, t = { duration: 350, easing: ease("spring") };
      move(cur, { transform: [`translateY(${k * 100}%)`, "none"] }, t);
      move(o, { transform: ["none", `translateY(${-k * 100}%)`] }, t).finished.then(() => o.remove(), () => o.remove());
    });
  }

  // строка уходит и возвращается на то же место вместе с отступами; передумать можно на полпути
  const SIZES = ["height", "marginBottom", "paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth"], sizes = e => { const c = getComputedStyle(e); return SIZES.map(k => c[k]); };
  const now = e => { const h = e.hidden ? SIZES.map(() => "0px") : sizes(e), o = e.hidden ? 0 : +getComputedStyle(e).opacity; e.getAnimations().forEach(a => a.cancel()); return [h, o]; };
  const between = (a, b) => Object.fromEntries(SIZES.map((k, i) => [k, [a[i], b[i]]]));
  function leave(e) {
    const [h, o] = now(e); e.style.overflow = "clip";
    const a = move(e, { ...between(h, SIZES.map(() => "0px")), opacity: [o, 0], transform: ["none", "translateX(-24px)"] }, { duration: 250, easing: ease("ease-out"), fill: "forwards" });
    return a.finished.then(() => { e.hidden = true; a.cancel(); e.style.overflow = ""; return true; }, () => false);
  }
  function back(e, i = 0) {
    const [h, o] = now(e); e.hidden = false; e.style.overflow = "clip";
    return move(e, { ...between(h, sizes(e)), opacity: [o, 1], transform: [parseFloat(h[0]) ? "none" : "translateX(-24px)", "none"] }, { duration: 350, delay: i * 40, easing: ease("spring") })
      .finished.then(() => { e.style.overflow = ""; }, () => {});
  }
  // порядок поменялся: каждая строка доезжает до своего места. Те, что за краем окна, просто встают
  function flip(box, change) {
    const was = new Map([...box.children].map(k => [k, k.getBoundingClientRect().top])), seen = y => y > -200 && y < innerHeight + 100;
    change();
    for (const k of box.children) {
      if (!was.has(k)) continue;
      k.getAnimations().filter(a => a.id === "flip").forEach(a => a.cancel());
      const y = k.getBoundingClientRect().top, d = was.get(k) - y; if (!d || !seen(y) && !seen(was.get(k))) continue;
      move(k, { transform: [`translateY(${d}px)`, "none"] }, { id: "flip", duration: 350, easing: ease("spring") });   // не settle: у сообщений свой переход на transform, он сглаживал бы каждый кадр
    }
  }

  // новый текст проявляется по словам; дольше 0,6 с не тянется
  function say(box, text) {
    const w = text.split(/(\s+)/), n = Math.ceil(w.length / 2), step = Math.min(30, 600 / n);
    const part = el("span", "", w.map(x => /\S/.test(x) ? `<span class="s-word">${esc(x)}</span>` : esc(x)).join("")); box.append(part);
    const all = [...part.children].map((x, i) => move(x, { opacity: [0, 1], transform: ["translateY(6px)", "none"], ...(n < 60 ? { filter: ["blur(4px)", "blur(0)"] } : {}) }, { duration: 300, delay: i * step, easing: ease("ease-out") }).finished);
    return Promise.all(all).then(() => part.replaceWith(text), () => {});
  }

  // подложка звучащего слова едет по строке; на новую строку или реплику переходит сразу
  let heard = null;
  function hear(word) {
    if (!word) { if (heard) { heard.remove(); heard = null; } return; }
    const p = word.closest(".s-say"), fresh = !heard || heard.parentNode !== p || heard._top !== word.offsetTop;
    if (fresh) { if (heard) heard.remove(); heard = el("i", "s-now"); p.append(heard); }
    heard._top = word.offsetTop;
    heard.style.width = word.offsetWidth + 4 + "px"; heard.style.height = word.offsetHeight + 2 + "px";
    heard.style.transform = `translate(${word.offsetLeft - 2}px,${word.offsetTop - 1}px)`;
  }

  // экраны вкладок: вперёд – справа, назад – слева; высота подстраивается
  function slide(box, to) {
    const all = [...box.children], cur = all.findIndex(p => !p.hidden), next = all[to]; if (cur === to || !next) return;
    const h = box.offsetHeight; box.getAnimations({ subtree: true }).forEach(a => a.cancel());
    all.forEach(p => p.hidden = p !== next);
    if (h !== box.offsetHeight) move(box, { height: [h + "px", box.offsetHeight + "px"] }, { duration: 350, easing: ease("spring") });
    move(next, { opacity: [0, 1], transform: [`translateX(${to > cur ? 24 : -24}px)`, "none"] }, { duration: 280, easing: ease("ease-out") });
  }

  // «готово»: галочка рисуется, вокруг разлетаются точки. Один раз на запись
  function done(state, text = words.done) {
    state.className = "s-state ok"; state.innerHTML = icon("circle-check", "s-draw") + esc(text);
    if (calm.matches) return;
    const r = state.firstChild.getBoundingClientRect(), col = getComputedStyle(state).color;
    for (let i = 0; i < 10; i++) {
      const s = el("i", "s-spark"), a = i / 10 * Math.PI * 2, d = i % 2 ? 24 : 17;
      s.style.cssText = `left:${r.left + r.width / 2}px;top:${r.top + r.height / 2}px;background:${col}`; document.body.append(s);
      move(s, { transform: ["translate(0,0) scale(1)", `translate(${Math.cos(a) * d}px,${Math.sin(a) * d}px) scale(0)`] }, { duration: 600, delay: 180, easing: ease("ease-out"), fill: "both" }).finished.finally(() => s.remove());
    }
  }

  // уровень звука, v от 0 до 1: значения приходят рывками, раз в 100 мс; полоса быстро поднимается и мягко оседает
  const levels = new Map(); let levT = 0, levAt = 0;
  function level(box, v) {
    if (!box.firstElementChild) box.append(el("i", "")); const s = levels.get(box) || { v: 0 }; s.to = Math.max(0, Math.min(1, v)); levels.set(box, s);
    if (!levT) { levAt = performance.now(); levT = requestAnimationFrame(levTick); }
  }
  function levTick(t) {
    const dt = Math.max(0, Math.min(100, t - levAt)); levAt = t; let busy = false;
    for (const [box, s] of levels) {
      if (!box.isConnected) { levels.delete(box); continue; }
      s.v += (s.to - s.v) * (1 - Math.exp(-dt / (s.to > s.v ? 90 : 280))); if (Math.abs(s.to - s.v) < .002) s.v = s.to; else busy = true;
      box.firstElementChild.style.transform = `scaleX(${s.v.toFixed(3)})`;
    }
    levT = busy ? requestAnimationFrame(levTick) : 0;
  }

  // подсветка за указателем. С клавиатуры переставляется сразу, без езды
  function glide(box, on, still) {
    let g = box.querySelector(":scope>.s-glide"); if (!g) { g = el("i", "s-glide"); box.prepend(g); still = true; }
    if (!on) { g.style.opacity = 0; return; }
    if (g.style.opacity !== "1") still = true;
    if (still) g.style.transition = "none";
    g.style.height = on.offsetHeight + "px"; g.style.transform = `translateY(${on.offsetTop}px)`; g.classList.toggle("danger", on.classList.contains("danger"));
    if (still) { g.offsetWidth; g.style.transition = ""; }
    g.style.opacity = 1;
  }

  // ---- список и меню: стрелки, Home/End, первая буква, Enter, Esc; у нижнего края открывается вверх
  let open = null;
  function closePop(focus) { if (!open) return; const o = open; open = null; o.anchor.setAttribute("aria-expanded", "false"); fade(o.box, 100); if (focus) o.anchor.focus(); }
  function pop(anchor, items, { role = "menu", value, pick } = {}) {
    if (open && open.anchor === anchor) return closePop(true);
    closePop();
    const box = el("div", "s-pop s-app s-scroll"); paint(box, anchor); box.setAttribute("role", role);
    for (const it of items) {
      if (it === "-") { box.append(el("div", "s-sep")); continue; }
      const b = el("button", "s-opt" + (it.danger ? " danger" : ""), (it.icon ? icon(it.icon) : it.dot !== undefined ? `<i class="s-dot" style="--v:var(--v${it.dot})"></i>` : "") + `<span data-full>${esc(it.text)}</span>` + (it.key ? `<kbd class="s-kbd">${it.key}</kbd>` : "") + (it.note || it.noteIcon ? `<small>${it.noteIcon ? icon(it.noteIcon) : ""}${esc(it.note || "")}</small>` : "") + (role === "listbox" ? icon("check", "s-tick") : ""));
      b.type = "button"; b.setAttribute("role", role === "listbox" ? "option" : "menuitem");
      if (it.key) b.dataset.key = it.key;
      if (role === "listbox") b.setAttribute("aria-selected", String(it.text === value));
      b.onclick = () => { closePop(true); pick && pick(it.text, it); };
      box.append(b);
    }
    [...box.children].forEach((x, i) => x.style.setProperty("--i", Math.min(i, 8)));
    raise(box, anchor.closest("dialog[open]"));
    const r = anchor.getBoundingClientRect(), up = r.bottom + 4 + box.offsetHeight > innerHeight - 8 && r.top > innerHeight / 2;
    if (role === "listbox") box.style.minWidth = r.width + "px";
    box.style.left = Math.max(8, Math.min(role === "listbox" ? r.left : r.right - box.offsetWidth, innerWidth - box.offsetWidth - 8)) + "px";
    box.style.top = (up ? r.top - 4 - box.offsetHeight : r.bottom + 4) + "px";
    box.style.transformOrigin = (role === "listbox" ? "left " : "right ") + (up ? "bottom" : "top");
    anchor.setAttribute("aria-expanded", "true"); open = { anchor, box };
    box.addEventListener("focusin", e => glide(box, e.target, !box._mouse)); // с клавиатуры – сразу
    box.addEventListener("pointermove", e => { const b = e.target.closest(".s-opt"); if (b && b !== document.activeElement) { box._mouse = true; b.focus({ preventScroll: true }); box._mouse = false; } });
    const first = box.querySelector('[aria-selected="true"]') || box.querySelector(".s-opt"); first.focus({ preventScroll: true });
    if (box.scrollHeight > box.clientHeight) box.scrollTop = first.offsetTop - box.clientHeight / 2;
    box.onkeydown = e => {
      const all = [...box.querySelectorAll(".s-opt")], i = all.indexOf(document.activeElement);
      const go = { ArrowDown: i + 1, ArrowUp: i - 1 + all.length, Home: 0, End: all.length - 1 }[e.key];
      if (go !== undefined) { e.preventDefault(); all[go % all.length].focus(); }
      else if (e.key === "Escape") { e.preventDefault(); closePop(true); }
      else if (e.key === "Tab") closePop(true);
      else if (e.key.length === 1 && all.some(b => b.dataset.key === e.key)) { e.preventDefault(); e.stopPropagation(); all.find(b => b.dataset.key === e.key).click(); }   // цифра из подсказки – выбрать
      else if (e.key.length === 1 && e.key !== " ") { const f = all.find(b => b.textContent.trim().toLowerCase().startsWith(e.key.toLowerCase())); f && f.focus(); }
    };
  }
  // ---- подсказки под полем: что уже есть с таким именем. Поле остаётся в фокусе; пока его не правили, видны все
  // items() – строки, pick(строка, клавишей) – выбрана щелчком или стрелками и Enter; -> убрать насовсем
  function suggest(input, items, pick) {
    const anchor = input.closest(".s-input,.s-person") || input, own = new AbortController(), on = (t, k, f, more) => t.addEventListener(k, f, { signal: own.signal, ...more });
    let box = null, at = -1, was = input.value.trim().toLowerCase();
    const close = () => { if (box) fade(box, 100); box = null; at = -1; };
    const put = () => {
      const r = anchor.getBoundingClientRect(), up = r.bottom + 4 + box.offsetHeight > innerHeight - 8 && r.top > innerHeight / 2;
      box.style.width = Math.max(r.width, 160) + "px"; box.style.left = Math.max(8, Math.min(r.left, innerWidth - box.offsetWidth - 8)) + "px";
      box.style.top = (up ? r.top - 4 - box.offsetHeight : r.bottom + 4) + "px"; box.style.transformOrigin = up ? "50% 100%" : "50% 0";
    };
    const show = () => {
      const q = input.value.trim().toLowerCase(), l = items().filter(s => q === was || s.toLowerCase().includes(q));
      if (!l.length) return close();
      if (!box) {
        box = el("div", "s-pop s-app s-scroll"); paint(box, input);
        box.onmousedown = e => { e.preventDefault(); const b = e.target.closest(".s-opt"); if (b && !e.button) choose(b); };
        raise(box, input.closest("dialog[open]"));
      }
      at = -1; box.innerHTML = l.map(s => `<button type="button" class="s-opt" tabindex="-1"><span>${esc(s)}</span></button>`).join(""); put();
    };
    const choose = (b, key) => { const s = b.textContent; close(); pick(s, !!key); };
    const start = () => { if (!box) show(); };
    on(input, "focus", () => { was = input.value.trim().toLowerCase(); start(); }); on(input, "click", start); on(input, "input", show); on(input, "blur", close);
    on(input, "keydown", e => {   // раньше обработчиков самого поля
      const l = box ? [...box.children] : [];
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault(); if (!l.length) return start();
        at = (at + (e.key === "ArrowDown" ? 1 : l.length - (at < 0 ? 0 : 1))) % l.length;
        l.forEach((b, i) => b.classList.toggle("is-hover", i === at)); l[at].scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter" && at >= 0) { e.preventDefault(); e.stopImmediatePropagation(); choose(l[at], true); }
      else if (e.key === "Enter" || e.key === "Escape") close();
    }, { capture: true });
    on(document, "scroll", e => { if (box && !box.contains(e.target) && e.target !== input) close(); }, { capture: true }); on(window, "resize", close);
    if (document.activeElement === input) start();
    return () => { close(); own.abort(); };
  }
  document.addEventListener("mousedown", e => { if (open && !open.box.contains(e.target) && !open.anchor.contains(e.target)) closePop(); });
  document.addEventListener("scroll", e => { if (open && !open.box.contains(e.target)) closePop(); }, true);
  addEventListener("resize", () => closePop());

  // ---- вкладки и сегменты: метка едет к выбранному
  const leftIn = (g, e) => { let x = 0; for (; e && e !== g; e = e.offsetParent) x += e.offsetLeft; return x; };   // вкладка с крестиком лежит в обёртке
  const marks = new WeakMap();
  // плашка тянется, как капля: не от скорости, а от разгона и остановки – трогается – вытягивается, встала – отдаёт назад, пока скользит – ровная.
  // Сила – 0,7 от снятой: в полную заметнее, чем надо. Числа сняты покадрово с панели вкладок iOS 26 (Glisse, MIT): жёсткость, затухание, запаздывание, растяжение на точку в секунду, предел, сплющивание
  function jelly(m, x) {
    const K = 109, C = 8.24, LAG = .356, GAIN = 9e-5, MOST = .189, F1 = 1.37, F2 = 2.43, STEP = 1 / 240, FORCE = .7;
    let speed = 0, trail = 0, stretch = 0, before = 0, last = 0, frame = 0;
    const step = now => {
      const dt = Math.min(.05, (now - last) / 1000), v = x.getVelocity(), n = Math.max(1, Math.ceil(dt / STEP)), h = dt / n, soft = 1 - Math.exp(-h / LAG); let rate = 0; last = now;
      for (let i = 1; i <= n; i++) { speed += ((before + (v - before) * i / n) * GAIN - speed) * soft; rate = K * (speed - trail) - C * stretch; stretch += rate * h; trail += stretch * h; }
      before = v;
      if (Math.abs(v) < 1 && Math.abs(stretch) < 5e-4 && Math.abs(rate) < .01) { speed = trail = stretch = before = frame = 0; m.style.scale = ""; return; }
      const s = MOST * Math.tanh(stretch / MOST), a = Math.abs(s) * FORCE; m.style.scale = `${1 + a} ${1 - F1 * a + F2 * a * a}`;
      frame = requestAnimationFrame(step);
    };
    return () => { if (!frame) { last = performance.now(); frame = requestAnimationFrame(step); } };
  }
  // деталь дотягивается до нового места и собирается: передний край едет быстрее заднего. put(начало, насколько длиннее обычного), most – предел в точках,
  // fast – за сколько секунд доходит передний край: на коротком пути он должен убежать быстрее
  function reach(at, most, fast, put) {
    const FORCE = .7, lead = Motion.motionValue(at), tail = Motion.motionValue(at); let way = 1, turn = 0;
    const longer = () => most * Math.tanh(Math.max(0, way * (lead.get() - tail.get())) * FORCE / most), draw = () => { const l = longer(); put(way > 0 ? lead.get() - l : lead.get(), l); };
    lead.on("change", draw); tail.on("change", draw);
    const jump = (a, b) => { lead.stop(); tail.stop(); lead.jump(a); tail.jump(b); };
    return {
      jump: x => { turn++; jump(x, x); draw(); },
      to(x, done) {
        const d = Math.sign(x - lead.get()) || way, my = ++turn, v = lead.getVelocity();
        if (d !== way) {   // развернули на ходу: передним становится другой край, а на экране ничего не прыгает
          const l = Math.min(longer(), most * .999), start = way > 0 ? lead.get() - l : lead.get(), head = d > 0 ? start + l : start;
          way = d; jump(head, head - d * Math.atanh(l / most) * most / FORCE);
        }
        draw();
        Promise.all([Motion.animate(lead, x, { ...spring(fast), velocity: v }), Motion.animate(tail, x, spring(.44, .1))]).then(() => { if (my === turn && done) done(); });
      },
    };
  }
  // переключатель: в покое место кружка задаёт CSS, --x и --w живут, пока он едет
  const knobs = new WeakMap(), KNOB = 20, PATH = 18;
  document.addEventListener("change", ev => {
    const e = ev.target; if (!e.matches || !e.matches(".s-switch") || !springy()) return;
    let k = knobs.get(e); if (!k) knobs.set(e, k = reach(0, 24, .14, (x, l) => { e.style.setProperty("--x", x + "px"); e.style.setProperty("--w", KNOB + l + "px"); e.style.setProperty("--ky", 1 - l * .009); }));
    if (!("moving" in e.dataset)) { e.dataset.moving = ""; k.jump(e.checked ? 0 : PATH); }
    k.to(e.checked ? PATH : 0, () => { delete e.dataset.moving; for (const n of ["--x", "--w", "--ky"]) e.style.removeProperty(n); });
  });
  // стекло отвечает на нажатие: подрастает на несколько точек и светится под указателем
  const pressed = new WeakMap();
  document.addEventListener("pointerdown", ev => {
    const e = ev.button === 0 && ev.target.closest && ev.target.closest(".s-btn.lens,.s-tabs.lens"); if (!e || !springy()) return;
    let s = pressed.get(e); if (!s) { s = Motion.motionValue(1); s.on("change", v => { e.style.scale = v === 1 ? "" : v; }); pressed.set(e, s); }
    const r = e.getBoundingClientRect(), at = p => { e.style.setProperty("--px", p.clientX - r.left + "px"); e.style.setProperty("--py", p.clientY - r.top + "px"); };
    e.dataset.press = e.dataset.pressed = ""; at(ev); Motion.animate(s, 1 + 6 / Math.max(r.width, r.height), { type: "spring", stiffness: 418, damping: 29 });
    const up = () => { delete e.dataset.pressed; removeEventListener("pointermove", at); removeEventListener("pointerup", up); removeEventListener("pointercancel", up); removeEventListener("blur", up); Motion.animate(s, 1, { type: "spring", stiffness: 230, damping: 23.7 }); };
    addEventListener("pointermove", at); addEventListener("pointerup", up); addEventListener("pointercancel", up); addEventListener("blur", up);
  });
  function mark(m, x, y, w, still) {   // плашка выбранного: x, y – куда, w – ширина (0 – не трогать)
    const to = { x, y, w }; let s = marks.get(m);
    if (springy() && m.closest("[aria-orientation=vertical]")) {   // столбик: плашка дотягивается до раздела
      if (!s) { const h = m.offsetHeight, wide = m.offsetWidth || 1; s = reach(y, 40, .2, (at, l) => { m.style.translate = `0px ${at}px`; m.style.height = l ? h + l + "px" : ""; m.style.scale = l ? `${1 - l * .09 / wide} 1` : ""; }); marks.set(m, s); still = true; }
      m.style.transition = "none"; if (still) s.jump(y); else s.to(y);
      return;
    }
    if (s && s.to) { s.jump(y); marks.delete(m); s = null; }
    if (springy()) {
      const put = () => { m.style.translate = `${s.x.get()}px ${s.y.get()}px`; if (s.w.get()) m.style.width = s.w.get() + "px"; };
      if (!s) { s = { x: Motion.motionValue(x), y: Motion.motionValue(y), w: Motion.motionValue(w) }; marks.set(m, s); for (const k of "xyw") s[k].on("change", put); if (m.closest(".s-tabs,.s-seg")) s.x.on("change", jelly(m, s.x)); still = true; }
      m.style.transition = "none";
      if (still) { for (const k of "xyw") { s[k].stop(); s[k].jump(to[k]); } put(); } else for (const k of "xyw") Motion.animate(s[k], to[k], spring(.32, .12));
      return;
    }
    if (s) { for (const k of "xyw") s[k].stop(); marks.delete(m); }
    m.style.transition = still || !m.style.translate ? "none" : "translate var(--t-mark) var(--spring),width var(--t-mark) var(--spring)";
    m.style.translate = `${x}px ${y}px`; if (w) m.style.width = w + "px";
  }
  function place(group, still) {
    const on = group.querySelector('[aria-selected="true"],[aria-pressed="true"]'), m = group.querySelector(".s-mark");
    if (!on || !m || !on.offsetWidth) return;
    const cell = on.closest(".s-cell") || on; mark(m, leftIn(group, cell), 0, cell.offsetWidth, still);
  }
  function choose(btn) {
    const g = btn.closest(".s-tabs,.s-seg"), a = g.classList.contains("s-tabs") ? "aria-selected" : "aria-pressed";
    g.querySelectorAll("button:not(.s-tab-x)").forEach(b => b.setAttribute(a, String(b === btn))); place(g);
  }

  // ---- подсказка: через полсекунды; к соседней кнопке переезжает
  let tip = null, tipT = 0, tipGone = 0;
  const tipEnd = () => { if (tip) { fade(tip, 100); tip = null; } };
  function tipOff() { clearTimeout(tipT); clearTimeout(tipGone); tipEnd(); }
  function tipOn(a) {
    clearTimeout(tipT); clearTimeout(tipGone);
    if (tip && ((tip.dataset.theme || "") !== tone(a) || tip.closest("dialog") !== a.closest("dialog"))) tipEnd();
    tipT = setTimeout(() => {
      if (!a.isConnected) return;
      if (!tip) { tip = el("div", "s-tip"); paint(tip, a); tip.setAttribute("role", "tooltip"); raise(tip, a.closest("dialog[open]")); }
      tip.textContent = a.dataset.tip || a.textContent; tip.style.width = tip.style.paddingInline = "";
      const r = a.getBoundingClientRect(), up = r.top > 40, side = a.matches(".s-hint"); tip.classList.toggle("s-beside", side);
      const line = document.createRange(); line.selectNodeContents(tip);   // плашка – по самой длинной строке, иначе справа пусто; делим на масштаб: подсказка ещё растёт
      const dot = v => Math.round(v / 4) * 4 + "px";   // шаг 4 – целые пиксели экрана и на 125, 150, 175 %: иначе край плашки рвётся
      const text = line.getBoundingClientRect().width * parseFloat(getComputedStyle(tip).width) / tip.getBoundingClientRect().width, wide = Math.ceil((text + 2 * parseFloat(getComputedStyle(tip).paddingLeft)) / 4) * 4; tip.style.width = wide + "px"; tip.style.paddingInline = (wide - text) / 2 - .25 + "px";
      tip.style.left = dot(Math.max(8, Math.min(r.left + r.width / 2 - tip.offsetWidth / 2, innerWidth - tip.offsetWidth - 8)));
      tip.style.top = dot(up ? r.top - tip.offsetHeight - 6 : r.bottom + 6);
      tip.style.transformOrigin = up ? "50% 100%" : "50% 0";
      if (side) { tip.style.left = dot(r.right + 8); tip.style.top = dot(r.top + r.height / 2 - tip.offsetHeight / 2); tip.style.transformOrigin = "0 50%"; }   // над вопросиком – заголовок, справа пусто
    }, tip ? 0 : a.matches(".s-hint") ? 60 : 500);
  }
  const tipAt = e => { const a = e.target.closest("[data-tip],[data-full]"); return a && (a.dataset.tip || a.scrollWidth > a.clientWidth) ? a : a && a.parentElement.closest("[data-tip]"); };   // data-full: подсказка, только если текст не поместился; иначе – та, что у строки
  const onRow = e => e && e.matches(".s-opt:hover");   // в меню фокус идёт за указателем: подсказку строки это не гасит
  document.addEventListener("mouseover", e => { const a = tipAt(e); if (!a || a.contains(e.relatedTarget)) return; tipOn(a); });
  document.addEventListener("mouseout", e => { const a = tipAt(e); if (a && !a.contains(e.relatedTarget)) { clearTimeout(tipT); tipGone = setTimeout(tipEnd, 120); } });
  document.addEventListener("focusin", e => { if (onRow(e.target)) return; const a = e.target.closest("[data-tip]"); tipOff(); if (a && a.matches(":focus-visible")) tipOn(a); });
  document.addEventListener("focusout", e => { if (!onRow(e.relatedTarget)) tipOff(); });
  document.addEventListener("mousedown", e => { if (!e.target.closest(".s-hint")) tipOff(); }); document.addEventListener("click", e => { const a = e.target.closest(".s-hint"); if (a) tipOn(a); });

  // ---- сообщение: с «Вернуть» живёт 6 секунд, ошибка – пока не закроют; под указателем не гаснет
  let stack = null;
  // место над нижними полосами окна (data-dock), чтобы не закрывать их кнопки; в окне-вопросе – у его края
  function sit() {
    if (!stack) return; let top = innerHeight - 12;
    if (!stack.closest("dialog")) document.querySelectorAll("[data-dock]").forEach(e => { if (!e.offsetHeight || !e.checkVisibility({ visibilityProperty: true })) return; let y = 0; for (let n = e; n; n = n.offsetParent) y += n.offsetTop; top = Math.min(top, y); });
    const still = !stack.children.length; if (still) stack.style.transition = "none";
    stack.style.bottom = innerHeight - top + 12 + "px"; if (still) { stack.offsetWidth; stack.style.transition = ""; }
  }
  const docks = new ResizeObserver(sit);
  function toast(text, { undo, error, from } = {}) {
    if (!stack) { stack = el("div", "s-toasts s-app"); stack.style.background = "none"; }
    const host = [...document.querySelectorAll("dialog[open]")].at(-1) || null; if (!stack.isConnected || stack.closest("dialog") !== host) raise(stack, host);
    document.querySelectorAll("[data-dock]").forEach(e => docks.observe(e)); sit();
    const t = el("div", "s-toast" + (error ? " err" : ""), (error ? icon("circle-x") : "") + `<span>${esc(text)}</span>`);
    paint(t, from); t.setAttribute("role", error ? "alert" : "status");
    let h = 0; const off = () => { clearTimeout(h); if (t.isConnected && !t.classList.contains("out")) { t.classList.add("out"); setTimeout(() => flip(stack, () => t.remove()), 180); } };
    const arm = () => { if (!error) h = setTimeout(off, undo ? 6000 : 4000); };
    if (undo) { const b = el("button", "s-btn ghost sm", words.undo); b.onclick = () => { off(); undo(); }; t.append(b); }
    if (error) { const b = el("button", "s-btn ghost icon sm", icon("x")); b.setAttribute("aria-label", words.close); b.onclick = off; t.append(b); }
    t.onmouseenter = () => clearTimeout(h); t.onmouseleave = arm;
    flip(stack, () => { stack.append(t); while (stack.children.length > 3) stack.firstChild.remove(); }); arm(); return off;
  }

  // окно закрылось, а сообщение в нём ещё не погасло: остаётся на странице
  document.addEventListener("close", e => { if (stack && e.target.contains(stack)) { raise(stack); sit(); } }, true);

  // ---- вопрос: фокус на «Отмена», опасное действие красное
  function ask(title, text, yes, { danger = true, from } = {}) {
    return new Promise(res => {
      const d = el("dialog", "s-dialog s-app", `<h2>${esc(title)}</h2>${text ? `<p>${esc(text)}</p>` : ""}<footer><button class="s-btn" autofocus value="">${words.cancel}</button><button class="s-btn ${danger ? "danger" : "primary"}" value="1">${esc(yes)}</button></footer>`);
      paint(d, from); document.body.append(d);
      d.addEventListener("click", e => { const b = e.target.closest("button"); if (b) d.close(b.value); else if (e.target === d) d.close(""); });
      d.addEventListener("close", () => { res(d.returnValue === "1"); setTimeout(() => d.remove(), 220); });
      d.showModal();
    });
  }
  return { words, icon, move, ease, less, springy, spring, shiftOf, hold, settle, track, toss, mark, level, pop, suggest, place, choose, toast, ask, theme, swap, roll, leave, back, flip, say, hear, slide, done };
})();
