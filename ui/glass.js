"use strict";
// Стекло и звук на экране: фон двух тем, преломление в краях плашек, волны. Здесь только рисование; что рисовать, говорят
// queue.js (большая карточка, пустой список), player.js (лента) и app.js (диктофон, общий ход).
// Правила скорости: то, что не движется, – готовая картинка; каждый кадр рисуется только живой кусочек у бегунка;
// вторая тема, спрятанные экраны и боковая панель готовятся заранее, пока окно ничем не занято.
const glass = (() => {
  const root = document.documentElement, dark = () => root.dataset.theme === "dark", one = s => document.querySelector(s);
  const css = n => getComputedStyle(root).getPropertyValue(n).trim();

  // ---------------------------------------------------------------- шум: одинаковый при каждом запуске
  const R = (() => { let s = 7; const p = Array.from({length: 4096}, () => (s = s * 16807 % 2147483647) / 2147483647); return (x, y) => p[(x * 57 + y * 131) & 4095]; })();
  const mix = (a, b, t) => a + (b - a) * t, ease = t => t * t * (3 - 2 * t);
  function noise(x, y) { const i = Math.floor(x), j = Math.floor(y), u = ease(x - i), w = ease(y - j); return mix(mix(R(i, j), R(i + 1, j), u), mix(R(i, j + 1), R(i + 1, j + 1), u), w); }

  // ---------------------------------------------------------------- фон: рисуется один раз на тему
  const FIELD = {   // ступени цвета и пятна света: x, y, ширина, высота, сила
    dark: {ramp: ["#050914", "#0a1530", "#17346c", "#4d7fc9", "#c6dcff"], spots: [[.66, .02, .3, .34, .66], [.98, .66, .3, .46, .84], [.1, 1, .44, .3, .62], [.3, .42, .34, .2, .3]], streak: .3},
    light: {ramp: ["#f4f8ff", "#dbe6f7", "#b5cbec", "#7ea2d8", "#4f79bb"], spots: [[.74, .08, .32, .28, .52], [.95, .62, .24, .46, .7], [.1, 1, .42, .26, .5]], streak: .26}};
  const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16)), painted = {}, soft = {};
  function* field(th) {   // по строкам: между ними можно остановиться
    const c = one(`.bg[data-tone=${th}]`), g = c.getContext("2d"), F = FIELD[th], ramp = F.ramp.map(rgb), W = c.width, H = c.height, im = g.createImageData(W, H);
    for (let y = 0, k = 0; y < H; y++) {
      for (let x = 0; x < W; x++, k += 4) {
        const u = x / W, v = y / H, warp = noise(u * 2.2 + 3, v * 2.6) - .5; let f = 0;
        for (const [a, b, w, h, s] of F.spots) { const dx = (u + warp * .22 - a) / w, dy = (v + warp * .16 - b) / h; f += s * Math.exp(-(dx * dx + dy * dy)); }
        const st = noise(u * 1.3 + 9, v * 13 + warp * 7) * .72 + noise(u * 2.6, v * 46 + warp * 12) * .28 - .5;
        f = Math.min(.999, Math.max(0, f * (1 + st * F.streak * 2.4))) * 4; const i = Math.floor(f), t = ease(f - i), a = ramp[i], b = ramp[Math.min(4, i + 1)];
        for (let q = 0; q < 3; q++) im.data[k + q] = mix(a[q], b[q], t); im.data[k + 3] = 255;
      }
      if (y % 6 === 5) yield;
    }
    g.putImageData(im, 0, 0); yield;
    // размытая копия – то, что видно сквозь боковую панель
    const b = document.createElement("canvas"); b.width = W; b.height = H; const q = b.getContext("2d", {willReadFrequently: true}); q.drawImage(c, 0, 0); q.filter = "blur(5px) saturate(1.5)"; q.drawImage(c, 0, 0); soft[th] = q.getImageData(0, 0, W, H).data; painted[th] = true;
  }
  function paint(th = root.dataset.theme) { if (!painted[th]) for (const _ of field(th)); }
  function grain() {
    const c = document.createElement("canvas"); c.width = c.height = 180; const g = c.getContext("2d"), m = g.createImageData(180, 180);
    for (let i = 0; i < m.data.length; i += 4) { m.data[i] = m.data[i + 1] = m.data[i + 2] = Math.random() > .5 ? 255 : 0; m.data[i + 3] = Math.random() * 5; }
    g.putImageData(m, 0, 0); one(".grain").style.backgroundImage = `url(${c.toDataURL()})`;
  }
  const spare = f => requestIdleCallback(f, {timeout: 3000});
  function ahead() {   // заранее, пока окно ничем не занято: другая тема и спрятанные экраны
    const th = dark() ? "light" : "dark", g = field(th);
    const step = d => { do { if (painted[th] || g.next().done) return spare(() => { side(th); warm(); }); } while (d.timeRemaining() > 3); spare(step); };
    spare(step);
  }
  function warm() { const l = [...document.querySelectorAll(".pane[hidden]")]; l.forEach(p => p.classList.add("warm")); setTimeout(() => l.forEach(p => p.classList.remove("warm")), 120); }

  // направление к ближайшему краю скруглённой плашки и расстояние до него: общее у линзы и боковой панели
  function edgeAt(x, y, w, h, r, out) {
    const px = x - w / 2, py = y - h / 2, qx = Math.abs(px) - w / 2 + r, qy = Math.abs(py) - h / 2 + r, far = Math.hypot(Math.max(qx, 0), Math.max(qy, 0));
    out[2] = r - far - Math.min(Math.max(qx, qy), 0); out[0] = out[1] = 0;
    if (qx > 0 && qy > 0) { out[0] = qx / (far || 1) * Math.sign(px); out[1] = qy / (far || 1) * Math.sign(py); } else if (qx > qy) out[0] = Math.sign(px); else out[1] = Math.sign(py);
  }

  // ---------------------------------------------------------------- линза: край плашки преломляет то, что под ней. data-lens="размытие сила край"
  const bent = new Map(), on = new Set(), holder = document.body.insertAdjacentElement("afterbegin", document.createElementNS("http://www.w3.org/2000/svg", "svg"));
  holder.setAttribute("aria-hidden", "true"); holder.style.cssText = "position:absolute;width:0;height:0";
  const free = () => { if (bent.size > 30) for (const [k, i] of bent) if (![...on].some(e => e._lens === k)) { document.getElementById(i).remove(); bent.delete(k); break; } };
  function lens(el) {
    const w = Math.round(el.offsetWidth), h = Math.round(el.offsetHeight), set = el.dataset.lens || "3 46 20", key = [w, h, set.replaceAll(" ", "-")].join("-"); if (!w || el._lens === key) return;
    el._lens = key; on.add(el);
    if (!bent.has(key)) {   // карта вдвое меньше плашки: края гладкие, при растяжении разницы нет
      const [blur, power, edge] = set.split(" ").map(Number), r = Math.min(h / 2, parseFloat(getComputedStyle(el).borderRadius)), c = document.createElement("canvas"), o = [0, 0, 0];
      c.width = Math.ceil(w / 2); c.height = Math.ceil(h / 2); const g = c.getContext("2d", {willReadFrequently: true}), m = g.createImageData(c.width, c.height);
      for (let y = 0, k = 0; y < c.height; y++) for (let x = 0; x < c.width; x++, k += 4) {
        edgeAt(x * 2 + 1, y * 2 + 1, w, h, r, o); const t = Math.max(0, 1 - Math.max(0, o[2]) / edge), a = t * t * t;
        m.data[k] = 128 - o[0] * a * 127; m.data[k + 1] = 128 - o[1] * a * 127; m.data[k + 2] = 128; m.data[k + 3] = 255;
      }
      g.putImageData(m, 0, 0);
      const id = "lens-" + key, chan = (n, p, row) => `<feDisplacementMap in="s" in2="m" scale="${p}" xChannelSelector="R" yChannelSelector="G" result="d${n}"/><feColorMatrix in="d${n}" values="${row}" result="${n}"/>`;
      holder.insertAdjacentHTML("beforeend", `<filter id="${id}" filterUnits="userSpaceOnUse" primitiveUnits="userSpaceOnUse" x="0" y="0" width="${w}" height="${h}" color-interpolation-filters="sRGB"><feImage href="${c.toDataURL()}" x="0" y="0" width="${w}" height="${h}" preserveAspectRatio="none" result="m"/><feGaussianBlur in="SourceGraphic" stdDeviation="${blur}" result="s"/>`
        + chan("r", power, "1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0") + chan("g", power * 1.12, "0 0 0 0 0 0 1 0 0 0 0 0 0 0 0 0 0 0 1 0") + chan("b", power * 1.24, "0 0 0 0 0 0 0 0 0 0 0 0 1 0 0 0 0 0 1 0") + `<feBlend in="r" in2="g" mode="screen" result="rg"/><feBlend in="rg" in2="b" mode="screen"/></filter>`);
      bent.set(key, id); free();
    }
    el.style.backdropFilter = `url(#${bent.get(key)}) saturate(1.4)`;
  }
  const sizes = new ResizeObserver(l => l.forEach(e => lens(e.target)));
  const watch = el => { if (!el._watched) { el._watched = true; sizes.observe(el); } };
  const drop = el => { sizes.unobserve(el); on.delete(el); };   // плашки больше не будет

  // боковая панель: за ней ничего не движется, поэтому преломление рисуется один раз на тему и размер окна
  const TINT = {dark: [11, 21, 44, .384], light: [255, 255, 255, .347]};
  function side(th = root.dataset.theme) {
    const el = one(".side"), win = one(".win"), W = win.clientWidth, H = win.clientHeight, w = el.offsetWidth, h = el.offsetHeight, c = el.querySelector(`.bent[data-tone=${th}]`), key = [W, H, w, h].join();
    if (!w || !soft[th] || c._k === key) return; c._k = key;
    const src = soft[th], X = el.offsetLeft, Y = el.offsetTop, cw = w >> 1, ch = h >> 1, T = TINT[th], o = [0, 0, 0]; c.width = cw; c.height = ch; const g = c.getContext("2d"), m = g.createImageData(cw, ch);
    const at = (x, y, q) => { x = Math.max(0, Math.min(478.9, x / W * 480)); y = Math.max(0, Math.min(298.9, y / H * 300)); const i = x | 0, j = y | 0, k = (j * 480 + i) * 4 + q; return mix(mix(src[k], src[k + 4], x - i), mix(src[k + 1920], src[k + 1924], x - i), y - j); };
    for (let y = 0, k = 0; y < ch; y++) for (let x = 0; x < cw; x++, k += 4) {
      edgeAt(x * 2 + 1, y * 2 + 1, w, h, 26, o); const a = Math.max(0, 1 - Math.max(0, o[2]) / 46) ** 3 * 75;
      for (let q = 0; q < 3; q++) { const s = a * (1 + q * .12); m.data[k + q] = mix(at(X + x * 2 - o[0] * s, Y + y * 2 - o[1] * s, q), T[q], T[3]); }
      if (th === "dark") { const l = Math.min(1, Math.max(0, (m.data[k] - 30) / 75)) * .78; m.data[k] = mix(m.data[k], 44, l); m.data[k + 1] = mix(m.data[k + 1], 90, l); m.data[k + 2] = mix(m.data[k + 2], 178, l); }   // под словами не светлее, чем читается
      m.data[k + 3] = 255;
    }
    g.putImageData(m, 0, 0);
  }

  // ---------------------------------------------------------------- волны
  function fit(c, w = c.clientWidth, h = c.clientHeight) { const d = devicePixelRatio, W = Math.round(w * d), H = Math.round(h * d); if (c.width !== W || c.height !== H) { c.width = W; c.height = H; } const g = c.getContext("2d"); g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h); return [g, w, h]; }
  const loud = i => { const a = noise(i * .16, 2), b = noise(i * .55, 7), q = noise(i * .045, 11); return Math.max(.1, Math.min(1, (a * .65 + b * .5) * (q < .3 ? .35 : 1.05))); };
  const leaf = (g, x, mid, a, k = 8.5) => { g.moveTo(x, mid - a); g.quadraticCurveTo(x + k, mid, x, mid + a); g.quadraticCurveTo(x - k, mid, x, mid - a); };
  const half = (g, x, mid, a) => { g.moveTo(x - 4.2, mid); g.quadraticCurveTo(x - 2.4, mid - a * .55, x, mid - a); g.quadraticCurveTo(x + 2.4, mid - a * .55, x + 4.2, mid); };
  const line = (g, x, h, thick = 1) => { g.fillStyle = dark() ? "rgb(255 255 255/.75)" : "rgb(11 26 55/.6)"; g.beginPath(); g.roundRect(x - thick / 2, 2, thick, h - 4, thick / 2); g.fill(); };
  function knob(g, x, mid, h, r = 11) { const D = dark(); line(g, x, h); g.beginPath(); g.arc(x, mid, r, 0, 7); g.fillStyle = D ? "rgb(20 30 60/.82)" : "rgb(255 255 255/.9)"; g.fill(); g.strokeStyle = D ? "rgb(255 255 255/.65)" : "rgb(11 26 55/.4)"; g.lineWidth = 1; g.stroke(); g.beginPath(); g.arc(x, mid, r * .27, 0, 7); g.fillStyle = D ? "#fff" : "#d2305f"; g.fill(); }

  // громкость записи под n листьев. Листьев всегда столько, сколько помещается, поэтому у длинной записи один лист – минуты:
  // размах растягивается от самого тихого места к самому громкому, но почти ровная запись остаётся почти ровной
  let shaped = [];
  function shape(text, n) {
    if (shaped[0] === text && shaped[1] === n) return shaped[2];
    const v = Array.from(text, x => parseInt(x, 36) / 35), k = v.length / (n + 1), leaves = [];
    for (let i = 0; i <= n; i++) {
      if (k > 1) { let s = 0, a = Math.floor(i * k), b = Math.max(a + 1, Math.min(v.length, Math.floor((i + 1) * k))); for (let j = a; j < b; j++) s += v[j]; leaves.push(s / (b - a)); }
      else { const x = Math.max(0, Math.min(v.length - 1, (i + .5) * k - .5)), j = Math.floor(x); leaves.push(mix(v[j], v[Math.min(v.length - 1, j + 1)], x - j)); }
    }
    const order = [...leaves].sort((a, b) => a - b), top = order[Math.floor(n * .95)], low = Math.min(order[Math.floor(n * .15)], top - .22);   // перерыв – редкость: дно шкалы не по нему
    const foot = Math.max(0, Math.min(.25, low));   // тихо, но не молчат – чуть выше самого низа
    shaped = [text, n, leaves.map(x => LOW + (1 - LOW) * Math.max(0, Math.min(1, foot + (1 - foot) * (x - low) / (top - low))) ** 1.4)];
    return shaped[2];
  }
  const LOW = .1;
  // большая карточка: распознанное светится, остальное – призрак. Дрожат только листья у черты, она скользит без остановок, поэтому
  // остальные листья и свечение – готовые формы: с чертой меняется лишь их окраска, а размытие считается один раз
  let flat = "", riseAt = -1e9;   // у какой записи волны ещё не было и когда она появилась
  const cold = document.createElement("canvas"), form = document.createElement("canvas"), hot = document.createElement("canvas"); let formKey = "", hotAt = -9, shownOn = null;
  function wave(c, part, id, t, text) {
    const d = devicePixelRatio, w = c.clientWidth, h = c.clientHeight; if (!w) return;
    const step = 9, mid = h / 2, head = Math.max(0, Math.min(w, w * part)), n = Math.ceil(w / step), D = dark(), high = text ? shape(text, n) : null;
    if (!high) flat = id; else if (flat === id) { flat = ""; riseAt = t ? performance.now() : -1e9; }
    const up = 1 - (1 - Math.min(1, (performance.now() - riseAt) / 700)) ** 3;   // звук прочитан – листья вырастают
    const amp = (i, near = 0) => (h / 2 - 8) * Math.min(1, (high ? mix(LOW, high[i], up) : LOW) * (1 + near * .2 * Math.sin(t / 260 + i)));
    const leaves = (g, a, b, live) => { g.beginPath(); for (let i = Math.max(0, a); i <= Math.min(n, b); i++) leaf(g, i * step, mid, amp(i, live ? Math.max(0, 1 - Math.abs(i * step - head) / 70) : 0)); g.fill(); };
    const ghost = D ? "rgb(170 198 245/.2)" : "rgb(40 72 130/.2)", warmth = g => { const l = g.createLinearGradient(0, 0, Math.max(1, head), 0); l.addColorStop(0, D ? "rgb(150 84 170/.35)" : "rgb(170 110 190/.35)"); l.addColorStop(.35, D ? "#c85a9e" : "#c94f93"); l.addColorStop(.8, "#f0567c"); l.addColorStop(1, "#ff6a55"); return l; };
    const key = [w, h, d, D, id, text, up].join(), fresh = key !== formKey, whole = fresh || shownOn !== c || Math.abs(head - hotAt) >= 2;
    if (fresh) {   // form – две полосы одна под другой: свечение и листья
      formKey = key; let [g] = fit(cold, w, h); g.fillStyle = ghost; leaves(g, 0, n);
      [g] = fit(form, w, h * 2); g.save(); g.beginPath(); g.rect(0, 0, w, h); g.clip(); g.filter = "blur(14px)"; leaves(g, 0, n); g.restore(); g.translate(0, h); leaves(g, 0, n);
    }
    if (whole) {   // окраска тянется до черты; на сдвиг меньше двух точек разницы не видно
      hotAt = head; const [g] = fit(hot, w, h * 2); g.drawImage(form, 0, 0, w * d, h * d * 2, 0, 0, w, h * 2);
      const paint = (y, fill, more) => { g.save(); g.beginPath(); g.rect(0, y, w, h); g.clip(); g.globalCompositeOperation = more; g.fillStyle = fill; g.fillRect(0, y, w, h); g.restore(); };
      const fade = g.createLinearGradient(head - 14, 0, head + 18, 0); fade.addColorStop(0, `rgb(0 0 0/${D ? .55 : .3})`); fade.addColorStop(1, "rgb(0 0 0/0)");
      paint(0, warmth(g), "source-in"); paint(0, fade, "destination-in"); paint(h, warmth(g), "source-in");
    }
    let g, x = 0, W = w; if (whole) { [g] = fit(c); shownOn = c; } else { g = c.getContext("2d"); x = Math.max(0, Math.floor(head / 2) * 2 - 100); W = Math.min(200, w - x); }
    const a = Math.ceil((head - 80) / step), b = Math.floor((head + 80) / step), lo = Math.max(0, (a - .5) * step), hi = Math.min(w, (b + .5) * step);   // между листьями a и b – живые
    const band = (from, to, draw) => { if (to <= from) return; g.save(); g.beginPath(); g.rect(from, 0, to - from, h); g.clip(); draw(); g.restore(); };
    g.save(); g.beginPath(); g.rect(x, 0, W, h); g.clip(); if (!whole) g.clearRect(x, 0, W, h);
    const strip = (from, y) => g.drawImage(from, x * d, y * d, W * d, h * d, x, 0, W, h);
    strip(hot, 0); band(0, lo, () => strip(hot, h)); band(hi, w, () => strip(cold, 0));
    band(head, w, () => { g.fillStyle = ghost; leaves(g, a, b, true); }); band(0, head, () => { g.fillStyle = warmth(g); leaves(g, a, b, true); });
    g.restore(); line(g, Math.max(1, Math.min(w - 1, head)), h, 2);   // черта, а не кружок: ход распознавания не перетащить
  }

  // лента в плеере: пройденное ярче. talk – кто когда говорит [с, по, номер цвета] по порядку; без него – одним цветом.
  // text – громкость записи, пока её нет – ровная; grown – насколько листья выросли, 0–1
  const film = document.createElement("canvas"); let filmKey = "";
  function lane(c, sec, all, talk, text, grown) {
    const up = 1 - (1 - Math.min(1, grown)) ** 3, d = devicePixelRatio, w = c.clientWidth, h = c.clientHeight, head = Math.round(w * Math.min(1, all ? sec / all : 0) * d) / d, pic = [w, h, d, dark(), all, text, up, talk && talk.sig].join(), key = pic + "|" + head; if (!w || c._k === key) return;
    c._k = key; const mid = h / 2;
    if (filmKey !== pic) {   // две полосы одна под другой: будущее и пройденное
      filmKey = pic; const [g] = fit(film, w, h * 2), step = 6, n = Math.ceil(w / step), high = text ? shape(text, n) : null, by = new Map(); let k = 0;
      for (let i = 0; i <= n; i++) {
        const s = i * step / w * all; if (talk) while (k < talk.length - 1 && talk[k][1] < s) k++;
        const said = talk && talk[k] && s >= talk[k][0] && s <= talk[k][1], col = !talk ? "--text2" : said ? "--v" + talk[k][2] % 8 : "--text4";
        if (!by.has(col)) by.set(col, new Path2D()); leaf(by.get(col), i * step, mid, (high ? mix(LOW, high[i], up) : LOW) * (mid - 3), 5.5);
      }
      for (const [col, p] of by) { g.fillStyle = css(col); g.globalAlpha = col.startsWith("--v") ? .62 : .38;   // бледнее – и цвет человека на синем станет серым
        g.fill(p); g.save(); g.translate(0, h); g.globalAlpha = 1; g.fill(p); g.restore(); }
    }
    const [g] = fit(c), cut = Math.round(head * d);
    if (cut < film.width) g.drawImage(film, cut, 0, film.width - cut, h * d, head, 0, w - head, h);
    if (cut) g.drawImage(film, 0, h * d, cut, h * d, 0, 0, head, h);
    knob(g, Math.max(8, Math.min(w - 8, head)), mid, h, 8);
  }

  // пустой список: точки, из которых вырастают листья – выше всего там, где держат файлы. up – насколько поднялась, 0–1; aim – где держат
  function hush(c, up, aim, t) {
    if (!c.clientWidth) return; const [g, w, h] = fit(c), mid = h / 2, D = dark(), n = Math.floor(w / 9), x0 = (w - (n - 1) * 9) / 2, hot = g.createLinearGradient(0, 0, w, 0), edge = i => Math.min(1, i / 8, (n - 1 - i) / 8);
    [[0, "rgb(200 90 158/.25)"], [.2, D ? "#c85a9e" : "#c94f93"], [.6, "#f0567c"], [.85, "#ff6a55"], [1, "rgb(255 106 85/.25)"]].forEach(([s, k]) => hot.addColorStop(s, k));
    if (up < .99) { g.globalAlpha = 1 - up; g.fillStyle = D ? "rgb(183 198 226/.42)" : "rgb(52 72 109/.38)"; for (let i = 0; i < n; i++) { g.beginPath(); g.arc(x0 + i * 9, mid, 1.4, 0, 7); g.fill(); } g.globalAlpha = 1; }
    if (up < .01) return; g.fillStyle = hot; g.beginPath(); for (let i = 0; i < n; i++) { const d = (i / n - aim) / .22, a = (.22 + .78 * Math.exp(-d * d)) * (loud(i) * .8 + .2) * edge(i) * (1 + .1 * Math.sin(t / 210 + i * .7)); leaf(g, x0 + i * 9, mid, Math.min(mid - 2, 1.5 + a * (mid - 6) * up), 8.5 * Math.min(1, up * 1.4)); } g.fill();
  }

  // диктофон: уровни настоящие. Вверх – микрофон, вниз – звук компьютера; лента уезжает влево от бегунка
  const tape = {hist: [], lev: [0, 0], phase: 0, beat: 0, key: "", rest: ""};
  const rewind = () => { tape.hist = []; tape.phase = 0; tape.beat++; };
  function deck(box, dt, going, to) {   // box – где рисовать; диктофон не на экране – ничего: лента только копится
    const STEP = 9, SPEED = 78, {lev} = tape;
    to.forEach((v, k) => { lev[k] += (v - lev[k]) * (1 - Math.exp(-dt * 1000 / (v > lev[k] ? 60 : 200))); if (Math.abs(v - lev[k]) < .003) lev[k] = v; });
    if (going) { tape.phase += dt * SPEED; while (tape.phase >= STEP) { tape.phase -= STEP; tape.hist.push([...lev]); tape.beat++; if (tape.hist.length > 400) tape.hist.shift(); } }
    if (!box) return; const past = box.querySelector(".past canvas"), tip = box.querySelector(".tip");
    const w = box.clientWidth, h = box.clientHeight, d = devicePixelRatio, mid = h / 2, D = dark(), head = w * .8, H = mid - 6, W = Math.ceil(head + 30), key = [w, h, d, D, tape.beat].join(), some = tape.hist.length > 0, rest = going ? "" : [key, lev].join(); if (!w || rest && rest === tape.rest) return;
    tape.rest = rest; box.classList.toggle("still", !some);
    if (key !== tape.key) {   // сказанное – готовая картинка со свечением: заново рисуется, когда прибавился лист, а между ними просто едет
      tape.key = key; past.style.width = W + "px"; const [q] = fit(past, W, h);
      const tint = l => { const f = q.createLinearGradient(0, 0, head, 0); l.forEach(([s, c]) => f.addColorStop(s, c)); return f; }, COL = [tint([[0, "rgb(150 84 170/0)"], [.3, D ? "#b0569f" : "#c94f93"], [.85, "#f0567c"], [1, "#ff6a55"]]), tint([[0, "rgb(80 110 200/0)"], [.3, D ? "#4f74c8" : "#5f83cf"], [1, D ? "#8fb8ff" : "#2f62c0"]])];
      const all = tape.hist, path = [0, 1].map(k => { const l = new Path2D(); for (let i = all.length - 1, x = head; i >= 0 && x > -20; i--, x -= STEP) half(l, x, mid, (k ? -1 : 1) * (2 + all[i][k] * H)); return l; });
      if (some) for (const glow of [1, 0]) { q.filter = glow ? "blur(12px)" : "none"; q.globalAlpha = glow ? D ? .5 : .25 : 1; path.forEach((l, k) => { q.fillStyle = COL[k]; q.fill(l); }); } q.filter = "none"; q.globalAlpha = 1;
    }
    past.style.transform = `translateX(${-tape.phase}px)`;
    const [g, , th] = fit(tip); for (const k of [0, 1]) if (some || !k) { g.fillStyle = k ? D ? "#8fb8ff" : "#2f62c0" : "#ff6a55"; g.beginPath(); half(g, 24, th / 2, (k ? -1 : 1) * (some ? 2 + lev[k] * H : 4 + lev[0] * H * .5)); g.fill(); }
    knob(g, 24, th / 2, th, 9);
  }

  const look = () => { paint(); side(); };   // сменилась тема
  let rz = 0;
  addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { side(); side(dark() ? "light" : "dark"); }, 120); });
  grain(); look(); document.querySelectorAll(".lens").forEach(watch); addEventListener("load", ahead);
  return {look, watch, drop, wave, lane, hush, deck, rewind};
})();
