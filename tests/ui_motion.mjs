// Настоящее окно в невидимом браузере: node ui_motion.mjs <браузер> <папка для профиля> <0 или 1 – «Меньше движения»>. Ответ – JSON для test_ui_motion.py
import {spawn} from "node:child_process"; import {existsSync, readFileSync} from "node:fs"; import path from "node:path"; import {pathToFileURL} from "node:url";
const [browser, profile, calm] = process.argv.slice(2), page = pathToFileURL(path.join(import.meta.dirname, "..", "ui", "app.html")).href, sleep = ms => new Promise(r => setTimeout(r, ms));
const child = spawn(browser, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run", "--disable-gpu", "--window-size=1300,860", "about:blank"], {stdio: "ignore"});
try {
  const file = path.join(profile, "DevToolsActivePort");
  for (let i = 0; i < 120 && !existsSync(file); i++) await sleep(250);
  await sleep(200); const port = readFileSync(file, "utf8").split("\n")[0];
  const tab = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === "page"), ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise((r, no) => { ws.onopen = r; ws.onerror = no; });
  let n = 0; const wait = new Map(), errors = [], o = {errors};
  ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id) { wait.get(d.id)(d.result ?? d.error); wait.delete(d.id); } else if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description ?? d.params.exceptionDetails.text); };
  const cdp = (method, params = {}) => new Promise(r => { wait.set(++n, r); ws.send(JSON.stringify({id: n, method, params})); });
  const run = async f => { const r = await cdp("Runtime.evaluate", {expression: `(${f})()`, awaitPromise: true, returnByValue: true}); if (r.exceptionDetails) throw Error(r.exceptionDetails.exception?.description); return r.result.value; };
  const press = async selector => {   // настоящее нажатие мышью в середину
    const p = await run(`() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; }`);
    for (const type of ["mousePressed", "mouseReleased"]) await cdp("Input.dispatchMouseEvent", {type, ...p, button: "left", clickCount: 1});
  };
  // где деталь и как менялась её длина за полторы секунды
  const watch = `(size, act) => new Promise(done => { const seen = []; act?.(); const t0 = performance.now(); (function f() { seen.push(size()); performance.now() - t0 < 1500 ? requestAnimationFrame(f) : done([Math.min(...seen), Math.max(...seen), seen.at(-1)]); })(); })`;
  const pill = `document.querySelector("#navList>.s-mark")`, off = `Math.round(${pill}.getBoundingClientRect().top - document.querySelector('#navList [aria-selected="true"]').getBoundingClientRect().top)`;
  const knob = `getComputedStyle(document.querySelector("#calm"), "::after")`;
  const look = async () => { await run(`() => { goPart("look", true); }`); await sleep(300); };
  await cdp("Runtime.enable"); await cdp("Page.enable");
  // на GitHub анимация в Windows выключена, а экран меньше: здесь важна программа, а не компьютер
  await cdp("Emulation.setEmulatedMedia", {features: [{name: "prefers-reduced-motion", value: process.env.SOYKA_TEST_MOTION ?? "no-preference"}]});
  await cdp("Emulation.setDeviceMetricsOverride", {width: 1300, height: 860, deviceScaleFactor: 1, mobile: false});
  await cdp("Page.navigate", {url: `${page}?theme=dark&calm=${calm}&glass=1&lang=ru`}); await sleep(1500);
  await run(`() => { document.querySelectorAll("dialog[open]").forEach(d => d.close()); document.querySelector("#openSet").click(); }`); await sleep(700); await look();
  // столбик: нажатие, потом три раздела подряд с разворотом на ходу
  await press('[data-go="models"]'); o.pill = await run(`() => (${watch})(() => ${pill}.getBoundingClientRect().height)`); o.pillOff = await run(`() => ${off}`);
  o.part = await run(`() => document.querySelector('#navList [aria-selected="true"]').dataset.go`);
  for (const go of ["about", "people", "dirs"]) { await press(`[data-go="${go}"]`); await sleep(70); }
  await sleep(1500); o.fastOff = await run(`() => ${off}`); o.fastHeight = await run(`() => ${pill}.getBoundingClientRect().height`);
  // переключатель: программа не подключена, поэтому слушатели окна убираем и смотрим только на движение
  await look(); await run(`() => { const e = document.querySelector("#calm"); e.onchange = null; e.checked = false; }`); await sleep(400);
  const width = `parseFloat(${knob}.width)`, at = `new DOMMatrix(${knob}.transform).e`;
  await press("#calm"); o.knob = await run(`() => (${watch})(() => ${width})`); o.on = await run(`() => [document.querySelector("#calm").checked, ${at}]`);
  for (let i = 0; i < 3; i++) { await press("#calm"); await sleep(60); }
  await sleep(1500); o.off = await run(`() => [document.querySelector("#calm").checked, ${at}]`); o.left = await run(`() => document.querySelector("#calm").getAttribute("style") || ""`);
  o.moving = await run(`() => "moving" in document.querySelector("#calm").dataset`);
  // вопросик: подсказка по нажатию, справа от него, ползунок не закрывает
  await run(`() => { goPart("more", true); }`); await sleep(300); await press(".s-hint"); await sleep(900);
  o.hint = await run(`() => { const box = e => e.getBoundingClientRect(), t = document.querySelector(".s-tip"), q = document.querySelector(".s-hint"); return t ? [t.textContent === q.dataset.tip, box(t).left >= box(q).right, box(t).right < box(document.querySelector("#threshold")).left, (() => { const l = document.createRange(); l.selectNodeContents(t); const a = box(l), b = box(t); return Math.abs(a.left - b.left - (b.right - a.right)) <= 2.5 && a.left - b.left >= parseFloat(getComputedStyle(t).borderTopLeftRadius) - .5; })()] : "нет подсказки"; }`);
  // короткая подсказка: одна строка, поля как у вопросика
  o.edge = await run(`async () => { const q = document.querySelector(".s-hint"), b = document.createElement("button"), wait = ms => new Promise(r => setTimeout(r, ms)), pads = t => { const l = document.createRange(); l.selectNodeContents(t); const a = l.getBoundingClientRect(), r = t.getBoundingClientRect(); return [a.top - r.top, Math.round(a.height / 17), (a.left - r.left) - (r.right - a.right)]; };
    const hint = pads(document.querySelector(".s-tip")); b.dataset.tip = "Скопировать текст"; b.style.cssText = "position:fixed;right:30px;top:200px;width:30px;height:30px"; q.closest("dialog").append(b);
    const over = e => e.dispatchEvent(new MouseEvent("mouseover", {bubbles: true})); over(b); await wait(900); over(b); await wait(900); const t = pads(document.querySelector(".s-tip")); b.remove();
    return [t[1], Math.abs(t[0] - hint[0]) < .5, Math.abs(t[2]) <= 2.5]; }`);
  // вкладки: плашка вытягивается и встаёт на место
  await run(`() => document.querySelectorAll("dialog[open]").forEach(d => d.close())`); await sleep(500);
  await press('[data-tab="t-rec"]'); o.tabs = await run(`() => (${watch})(() => document.querySelector("#tabs .s-mark").getBoundingClientRect().height)`);
  o.tabsOff = await run(`() => Math.round(document.querySelector("#tabs .s-mark").getBoundingClientRect().left - document.querySelector('[data-tab="t-rec"]').getBoundingClientRect().left)`);
  // длинное имя в меню: многоточие, а под указателем – подсказка с полным именем
  await run(`() => { const b = document.body.appendChild(Object.assign(document.createElement("button"), {id: "menuHere"})); b.style.cssText = "position:fixed;left:300px;top:200px;width:30px;height:30px"; soykaUI.pop(b, [{text: "Ю"}, {text: "Константин Константинович Константинопольский-Заречный, отдел закупок"}], {role: "listbox", value: "Ю"}); }`); await sleep(500);
  const row = await run(`() => { const r = document.querySelectorAll(".s-pop .s-opt")[1].getBoundingClientRect(); return {x: r.x + 60, y: r.y + r.height / 2}; }`);
  for (const dx of [0, 3]) await cdp("Input.dispatchMouseEvent", {type: "mouseMoved", x: row.x + dx, y: row.y}); await sleep(900);
  o.full = await run(`() => { const s = document.querySelectorAll(".s-pop .s-opt>span")[1]; return [s.scrollWidth > s.clientWidth, getComputedStyle(s).textOverflow, document.querySelector(".s-tip")?.textContent === s.textContent]; }`);
  // участники в узкой строке: вместо обрывка имени – «+2»; когда место есть – имя
  o.few = await run(`() => [70, 190].map(w => { const a = document.body.appendChild(document.createElement("div")); a.className = "about"; a.style.cssText = "display:flex;gap:8px;overflow:hidden;width:" + w + "px"; a.innerHTML = ["Александра Вишневская", "Пётр"].map(n => '<span class="s-person"><i></i><span>' + n + "</span></span>").join(""); fitPeople(a); const got = [...a.children].filter(e => !e.hidden).map(e => e.textContent); a.remove(); return got; })`);
  ws.close(); process.stdout.write(JSON.stringify(o));
} finally { child.kill(); }
