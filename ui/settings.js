// Окно настроек (app.html, #set): разделы слева, справа – вид, папки, модели, люди, дополнительно.
// Закачки моделей общие с боковой колонкой (side.js: dl, loadHtml, кнопки data-get и data-nope), люди – из app.js (voices).

// ---------------------------------------------------------------- окно и разделы
const setDlg = $("set"), setOpener = $("openSet"), navs = [...document.querySelectorAll("#navList button")], parts = [...setDlg.querySelectorAll(".part")];
let part = "models";
function goPart(name, still) {
  const from = navs.findIndex(b => b.dataset.go === part), to = navs.findIndex(b => b.dataset.go === name);
  part = name;
  navs.forEach((b, i) => { b.setAttribute("aria-selected", String(i === to)); b.tabIndex = i === to ? 0 : -1; });
  parts.forEach(p => p.hidden = p.dataset.part !== name);
  const shown = parts.find(p => !p.hidden);
  if (navs[to].offsetWidth) soykaUI.mark(setDlg.querySelector("#navList>.s-mark"), 0, navs[to].offsetTop, 0, still);
  shown.querySelectorAll(".s-seg").forEach(g => soykaUI.place(g, true));
  if (!still && from !== to) soykaUI.move(shown, {opacity: [0, 1], transform: [`translateY(${to > from ? 16 : -16}px)`, "none"]}, {duration: 280, easing: soykaUI.ease("ease-out")});
}
setOpener.onclick = e => {   // растёт из своей кнопки: точка роста – середина кнопки в координатах окна
  if (setDlg.open) return;
  if (api) { loadModels(); loadSettings(); }
  setDlg.showModal(); setOpener.setAttribute("aria-expanded", "true");
  const r = setOpener.getBoundingClientRect();
  setDlg.style.transformOrigin = `${r.left + r.width / 2 - (innerWidth - setDlg.offsetWidth) / 2}px ${r.top + r.height / 2 - (innerHeight - setDlg.offsetHeight) / 2}px`;
  // фокус – на раздел; рамка видна, только если открыли с клавиатуры (detail 0), как принято в программах
  // окно само ставит фокус на раздел и решает про рамку по последней клавише (Esc) – снять и поставить заново
  goPart(part, true); const nb = navs.find(b => b.dataset.go === part); if (document.activeElement === nb) nb.blur(); nb.focus({preventScroll: true, focusVisible: e.detail === 0});
};
$("closeSet").onclick = () => setDlg.close();
setDlg.addEventListener("mousedown", e => { setDlg._out = e.target === setDlg; });
setDlg.addEventListener("click", e => { if (e.target === setDlg && setDlg._out) setDlg.close(); });
setDlg.addEventListener("close", () => setOpener.setAttribute("aria-expanded", "false"));
navs.forEach((b, i) => {
  b.onclick = () => goPart(b.dataset.go);
  b.onkeydown = e => {
    const n = {ArrowDown: i + 1, ArrowUp: i - 1 + navs.length, Home: 0, End: navs.length - 1}[e.key];
    if (n === undefined) return;
    e.preventDefault(); const t = navs[n % navs.length]; goPart(t.dataset.go, true); t.focus();
  };
});
setDlg.querySelectorAll(".part-in").forEach(p => p.addEventListener("scroll", () => p.parentNode.classList.toggle("rolled", p.scrollTop > 0)));

// ---------------------------------------------------------------- внешний вид: тема, стекло, язык, меньше движения
// всё сохраняется в settings.json (app.py, set_look), а при запуске приходит в адресе страницы: вид ставится до первого показа
const page = document.documentElement, night = matchMedia("(prefers-color-scheme: dark)");
const look = {theme: page.dataset.look || "auto", lang: LANG, calm: page.dataset.calm === "1", glass: !page.hasAttribute("data-solid")};
const tone = v => v === "auto" ? (night.matches ? "dark" : "light") : v;
async function saveLook(changes) {
  Object.assign(look, changes); keepLook();
  const r = api && await api.set_look(changes);
  if (r && r.error) toast(r.error, true);
  return !!r && !r.error;
}
function keepLook() {   // и в адрес: перезагруженная страница сразу будет такой же
  const q = new URLSearchParams(location.search);
  q.set("theme", look.theme); q.set("lang", look.lang); q.set("calm", look.calm ? "1" : "0"); q.set("glass", look.glass ? "1" : "0");
  history.replaceState(null, "", "?" + q);
}
function applyLook(s) {   // при запуске: в адресе мог остаться вид прежнего запуска страницы, сохранён – этот
  if (s.theme !== look.theme) { look.theme = s.theme; page.dataset.look = s.theme; setDlg.querySelector(`[name=look][value="${s.theme}"]`).checked = true; setTheme(tone(s.theme)); }
  if (s.calm !== look.calm) { look.calm = s.calm; showCalm(); }
  if ("glass" in s && s.glass !== look.glass) { look.glass = s.glass; showGlass(); }
  keepLook();
}
function frame() { if (api) api.frame(page.dataset.theme === "dark"); }   // верхняя полоса окна – под тему
function setTheme(v) { page.dataset.theme = v; frame(); glass.look(); drawBig(); drawStrip(); if (!$("none").hidden) drawHush(0); }   // фон, панель и волны – картинки: каждой теме свои
night.addEventListener("change", () => { look.theme === "auto" ? setTheme(tone("auto")) : frame(); });   // Windows сменила тему – полосу она тоже перекрасила
setDlg.querySelector(`[name=look][value="${look.theme}"]`).checked = true;
// волна темы – от места нажатия, с клавиатуры – от середины карточки
let press = null;
$("looks").addEventListener("pointerdown", e => { press = {clientX: e.clientX, clientY: e.clientY, detail: 1}; });
$("looks").onchange = e => {
  const v = tone(e.target.value), r = e.target.closest(".look").getBoundingClientRect();
  const at = press || {clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, detail: 1};
  press = null; saveLook({theme: e.target.value});
  if (v !== page.dataset.theme) soykaUI.theme(() => setTheme(v), at);
};
// «Стекло» выключено – панели сплошные: видеокарта не размывает то, что под ними
function showGlass() { $("glassOn").checked = look.glass; page.toggleAttribute("data-solid", !look.glass); }
$("glassOn").onchange = e => { saveLook({glass: e.target.checked}); showGlass(); };
showGlass();
// язык: надписи разложены по всей странице – она открывается заново, на том же месте
const LANGS = {ru: "Русский", en: "English"};
const drawLang = () => choice("progLang", Object.entries(LANGS).map(([id, text]) => ({id, text})), LANG, {pick: setLang});
async function setLang(lang) {
  if (!snap || snap.busy || rec.recording || recBusy) return toast(T("Язык меняется, когда очередь стоит и запись не идёт"));
  if (!await saveLook({lang})) { look.lang = LANG; return keepLook(); }
  for (const x of rvs.values()) if (x.ed) { x.ed.finish(); flushDraft(x); }   // набранное только что – в черновики
  await rvDraftChain;
  sessionStorage.setItem("soyka-back", JSON.stringify({tab: tabNow, part, reviews: [...rvs.values()].map(x => [x.rec, x.tag])}));
  location.reload();
}
async function comeBack() {   // после смены языка: те же вкладки правок и открытые настройки
  const was = JSON.parse(sessionStorage.getItem("soyka-back") || "null");
  sessionStorage.removeItem("soyka-back");
  if (!was) return;
  for (const [id, tag] of was.reviews) { const it = itemOf(id); if (it) await openReview(it, tag); }
  if (was.tab !== "t-review" || !rv) showTab(was.tab === "t-review" ? "t-queue" : was.tab);
  part = was.part; setOpener.click();
}
drawLang();
// «Меньше движения»: выключены эффекты в самой Windows – движения уже нет, и включить его отсюда нельзя
const still = matchMedia("(prefers-reduced-motion: reduce)"), calm = $("calm"), calmText = $("calmSay").textContent;
function showCalm() {
  calm.checked = still.matches || look.calm; calm.disabled = still.matches;
  $("calmSay").textContent = still.matches ? T("Анимация отключена в настройках Windows") : calmText;
  soykaUI.less(look.calm);
}
calm.onchange = () => { saveLook({calm: calm.checked}); showCalm(); };
still.addEventListener("change", showCalm); showCalm();

// ---------------------------------------------------------------- папки и модель по умолчанию
let defaultKey = "";
async function loadSettings(first) {
  const s = await api.settings();
  if (s.error) return toast(s.error);
  if (first) applyLook(s);
  Object.assign(copying, s.copy); drawCopy();
  for (const [id, path] of [["mdir", s.models_dir], ["rdir", s.recordings_dir]]) { $(id).textContent = path; $(id).dataset.tip = path; }
  $("logRow").hidden = !s.log;   // журнал ведёт только версия на Rust
  defaultKey = s.default_model; drawDefault();
}
$("openLog").onclick = async () => toast(await api.open_log());
$("chModels").onclick = async () => { const s = await api.choose_dir("models"); if (s.error) toast(s.error); loadSettings(); refresh(); };
$("chRec").onclick = async () => { const s = await api.choose_dir("recordings"); if (s.error) toast(s.error); loadSettings(); };
$("openModels").onclick = async () => toast(await api.open_dir("models"));
$("openRec").onclick = async () => toast(await api.open_dir("recordings"));

const modelChoices = () => {   // и для модели очереди справа: Whisper – после черты, у нескачанных – значок (размер – под полем, когда выбрана)
  const at = info.models.findIndex(x => x.asr === "whisper");
  const list = info.models.map(x => { const r = modelRows.find(r => r.key === x.key); return {id: x.key, text: x.title, ...(r && !r.downloaded ? {noteIcon: "download"} : {})}; });
  if (at > 0) list.splice(at, 0, "-");
  return list;
};
function drawDefault() {
  if (!info) return;
  choice("defModel", modelChoices(), defaultKey, {pick: async key => {
    const s = await api.set_default_model(key);
    if (s.error) toast(s.error); else { defaultKey = s.default_model; toast(s.message); }
    drawDefault(); refresh();
  }});
  const r = modelRows.find(x => x.key === defaultKey), need = r && !r.downloaded && !dl.jobs.includes(r.key);
  $("defNote").textContent = need ? T("Не скачана: скачайте её в списке ниже") : T("Подставляется при запуске программы");
  $("defNote").classList.toggle("warn", !!need);
}

// ---------------------------------------------------------------- модели: по семействам, состояние и кнопка у каждой
async function loadModels() {
  const r = await api.models();
  if (r.error) return toast(r.error);
  modelRows = r.rows;
  if (liveNeed && !rowNeed(liveNeed)) { liveNeed = ""; $("liveNote").textContent = ""; }   // модель «Текста на ходу» скачалась
  renderModels(); drawNeeds(); drawDefault();
}
const sizeText = mb => T`${mb.toLocaleString(LOCALE)} МБ`;   // везде МБ: 1 530 МБ
const FAMILIES = [
  {title: "GigaAM", sub: T("в основном для русской речи, быстрее Whisper"), has: r => r.key.startsWith("gigaam")},
  {title: "Whisper", sub: T("около 100 языков, лучше пишет английские названия, но медленнее GigaAM"), has: r => r.key.startsWith("whisper")},
  {title: T("Ускорение на видеокарте"), sub: "", has: r => r.tool || r.cache},
  {title: T("Разметка голоса"), sub: T("для «Спикеров»"), has: r => r.group === "roles"},
];
const ABOUT = {
  "gigaam-v4-rnnt": T("Русский и английский. Самая\u00a0быстрая"), "gigaam-v4-rnnt-cpp": T("RNN-T, но и на видеокарте. На проверке"), "gigaam-v4-ctc": T("Немного медленнее RNN-T"), "gigaam-ml-v2": T("21 язык. Медленнее v4 в 2–\u20603 раза"),
  "whisper-small": T("Самая быстрая из Whisper"), "whisper-medium": T("Точнее small, но медленнее"),
  "whisper-large-v3-turbo": T("Точнее medium"), "whisper-large-v3": T("Самая точная и самая медленная"),
  openvino: T("Вдвое ускоряет GigaAM на встроенной видеокарте Intel. Ошибок может стать больше"),
  cublas: T("Нужна Whisper на видеокарте NVIDIA: с ней он работает намного быстрее, чем на процессоре"),
  "openvino-cache": T("Модели, подготовленные для видеокарты Intel. Удалённые соберутся заново"),
  roles: T("Определяет, кто говорит"),
};
// в программе на Rust прежней GigaAM v4 нет: описание, отличающее от неё, не нужно
const aboutModel = r => ABOUT[r.key === "gigaam-v4-rnnt-cpp" && !modelRows.some(x => x.key === "gigaam-v4-rnnt") ? "gigaam-v4-rnnt" : r.key] || "";
let modelsSig = "";
function modelKind(r) {
  const n = dl.jobs.indexOf(r.key);
  return r.pending ? "pending" : n === 0 ? "load" : n > 0 ? "wait" : r.downloaded ? "have" : r.present ? "part" : "get";
}
function renderModels() {
  const box = $("modList"), sig = modelRows.map(r => r.key).join();
  if (sig !== modelsSig) {   // набор моделей поменялся (нашлась видеокарта) – каркас заново, строки дорисует цикл ниже
    modelsSig = sig;
    box.innerHTML = FAMILIES.map(f => {
      const rows = modelRows.filter(f.has);
      return rows.length ? `<div class="card"><h3>${esc(f.title)}${f.sub ? `<span>${esc(f.sub)}</span>` : ""}</h3><ul>${rows.map(r =>
        `<li><div class="mod" data-mod="${esc(r.key)}"><div><b>${esc(tr(r.title))}</b><div class="s-help">${esc(aboutModel(r))}</div><div class="s-help warn" data-why></div></div><div data-st></div><span class="size"></span><div class="act"></div></div></li>`).join("")}</ul></div>` : "";
    }).join("");
  }
  for (const r of modelRows) {
    const m = box.querySelector(`[data-mod="${CSS.escape(r.key)}"]`), k = modelKind(r), env = r.tool && r.downloaded && !r.present;   // OpenVINO стоит в окружении: размер не наш
    const why = m.querySelector("[data-why]");
    if (why.textContent !== tr(r.problem || "")) why.textContent = tr(r.problem || "");
    // пока качается – на диске лишь часть; недокачанная – «сколько / из скольких»
    m.querySelector(".size").textContent = r.pending || env || k === "load" || k === "wait" ? "" : k === "part" && r.full > r.mb ? `${r.mb.toLocaleString(LOCALE)} / ${sizeText(r.full)}` : sizeText(r.mb);
    const key = `${k}|${r.present}`;
    if (m.dataset.k === key) continue;
    const was = m.dataset.k || "", held = m.contains(document.activeElement), st = m.querySelector("[data-st]"), act = m.querySelector(".act");
    m.dataset.k = key;
    const [yes, part] = r.tool ? [T("Скачан"), T("Скачан не полностью")] : [T("Скачана"), T("Скачана не полностью")];
    const del = `<button class="s-btn sm remove" data-del="${esc(r.key)}">${I("trash-2")}${T`Удалить`}</button>`;
    st.innerHTML = k === "pending" ? `<span class="s-help">${T`Удалится при следующем запуске`}</span>` : k === "load" || k === "wait" ? loadHtml(r.key)
      : k === "have" ? (r.cache ? "" : `<span class="s-state">${I("check")}${yes}</span>`) : k === "part" ? `<span class="s-help">${part}</span><button class="s-btn ghost icon sm" data-del="${esc(r.key)}" data-tip="${T`Удалить скачанное`}" aria-label="${T`Удалить скачанное`}">${I("trash-2")}</button>` : "";
    act.innerHTML = k === "have" ? (r.present ? del : "")
      : k === "get" || k === "part" ? `<button class="s-btn sm" data-get="${esc(r.key)}">${I("download")}${T`Скачать`}</button>` : "";
    if (k === "have" && was.startsWith("load|") && got === r.key && m.offsetParent && st.firstChild) soykaUI.done(st.firstChild, yes);
    if (held) { const b = act.querySelector("button") || st.querySelector("button"); if (b) b.focus(); }
  }
  drawPct(); drawDefault();
}
$("modList").addEventListener("click", async e => {
  const b = e.target.closest("[data-del]");
  if (!b) return;
  const r = modelRows.find(x => x.key === b.dataset.del);
  if (!r || !await ask(T`Удалить ${tr(r.title)}?`, T("Удалить"))) return;
  const s = await api.delete_model(r.key);
  if (s.error) return toast(s.error, true);
  modelRows = s.rows; renderModels(); drawNeeds(); refresh(); toast(s.message);
});

// ---------------------------------------------------------------- люди
// имя меняется прямо в строке (карандаш), как у записи в очереди; если человек есть в готовых расшифровках – вопрос, менять ли и там
let ren = null;   // {old, name, err}: строка, где правят имя
function renderVoices(force) {
  const box = $("voices"), f = box.querySelector("input");
  if (!force && f && document.activeElement === f) return;   // правят имя: список не перерисовывать под рукой
  const me = voices.find(v => v.me), list = [...(me ? [me] : []), ...voices.filter(v => !v.me)];
  box.innerHTML = (me ? "" : `<li><div class="man"><i></i><div class="who">${T`Вы`}</div><span></span><div class="ctl"><button class="s-btn sm" data-me>${T`Указать имя`}</button></div></div></li>`) +
    list.map(v => {
      const i = voices.indexOf(v), editing = ren && ren.old === v.name;
      const who = editing ? `<div class="s-input${ren.err ? " bad" : ""}"><input value="${esc(ren.name)}" aria-label="${T`Имя`}" maxlength="200" spellcheck="false" autocomplete="off"></div>`
        : `<span>${esc(v.name)}</span>${v.me ? `<span class="s-tag">${T`вы`}</span>` : ""}<button class="s-btn ghost icon sm" data-ren="${esc(v.name)}" data-tip="${T`Переименовать`}" aria-label="${T`Переименовать ${esc(v.name)}`}">${I("pencil")}</button>`;
      // удалять нечего – на месте кнопки пустое место той же ширины: «образцов голоса» у всех строк столбиком
      const del = v.me && !v.n ? `<span class="s-btn sm" aria-hidden="true" style="visibility:hidden">${I("trash-2")}${T`Удалить`}</span>` : `<button class="s-btn sm remove" data-rm="${esc(v.name)}">${I("trash-2")}${T`Удалить`}</button>`;
      return `<li><div class="man" style="--v:var(--v${i % 8})"><i></i><div class="who">${who}</div><span class="s-meta">${T`образцов голоса: ${v.n}`}</span><div class="ctl">${del}</div></div>${editing ? `<div class="s-help err" role="alert">${esc(tr(ren.err || ""))}</div>` : ""}</li>`;
    }).join("");
  const inp = box.querySelector("input");
  if (!inp) return;
  inp.focus(); inp.select();
  let over = false;
  const end = (ok, back) => {
    if (over) return;
    over = true;
    const name = inp.value.trim(), old = ren.old;
    ren = null; renderVoices(true);
    if (back) { const b = $("voices").querySelector(`[data-ren="${CSS.escape(old)}"]`); if (b) b.focus(); }
    if (ok && name && name !== old) renamePerson(old, name);
  };
  inp.oninput = () => { ren.name = inp.value; ren.err = ""; inp.parentNode.classList.remove("bad"); inp.closest("li").querySelector(".err").textContent = ""; };
  inp.onkeydown = e => { if (e.key === "Enter" || e.key === "Escape") { e.preventDefault(); end(e.key === "Enter", true); } };
  inp.onblur = () => end(true);
}
function renBack(old, name, err) {   // имя не подошло: снова в поле, причина под строкой
  ren = {old, name, err}; renderVoices(true);
}
async function renamePerson(old, name, sure = false, files) {
  if (files === undefined) {
    const u = await api.person_usage(old), n = u.files || 0;
    files = n ? await ask3(T`«${old}» есть в ${n} ${plural(n, T("готовой расшифровке"), T("готовых расшифровках"), T("готовых расшифровках"))}`, "", T("Только в «Людях»"), T("Поменять и там")) : "mid";
    if (!files) return;
  }
  const r = await api.rename_person(old, name, files === "yes", sure);
  if (r.confirm) {
    if (await ask(r.confirm, T("Да, мой"), "", false)) return renamePerson(old, name, true, files);
    return renBack(old, name, T("Выберите другое имя"));
  }
  if (r.error && !r.people) return renBack(old, name, r.error);
  const back = !document.activeElement || document.activeElement === document.body || $("voices").contains(document.activeElement);
  setPeople(r.people); refresh();
  if (back) { const p = $("voices").querySelector(`[data-ren="${CSS.escape(name)}"]`); if (p) p.focus(); }
  toast(r.error || (r.changed ? T`Имя поменялось в ${r.changed} ${plural(r.changed, T("расшифровке"), T("расшифровках"), T("расшифровках"))}` : ""));
}
$("voices").onclick = async e => {
  let b;
  if (e.target.closest("[data-me]")) askMe(false);
  else if ((b = e.target.closest("[data-ren]"))) { ren = {old: b.dataset.ren, name: b.dataset.ren, err: ""}; renderVoices(true); }
  else if ((b = e.target.closest("[data-rm]"))) {
    const v = voices.find(x => x.name === b.dataset.rm);
    if (!v || !await (v.me ? ask(T("Удалить образцы вашего голоса?"), T("Удалить"), T("Имя останется, голос запишется заново"))
      : ask(T`Удалить голос «${v.name}»?`, T("Удалить"), T("Он уберётся и из записей в очереди")))) return;
    const r = await api.delete_voice(v.name);
    if (r.error) return toast(r.error, true);
    setPeople(r); refresh();
  }
};

// ---------------------------------------------------------------- дополнительно: потоки и пороги
const num = v => (+v).toLocaleString(LOCALE, {maximumFractionDigits: 2});
function showRange(id, v) {
  const k = $(id);
  if (v !== undefined && document.activeElement !== k) k.value = v;
  k.style.setProperty("--p", (k.value - k.min) / (k.max - k.min) * 100 + "%");
  k.nextElementSibling.textContent = num(k.value);
}
function drawMore() {
  if (snap) { showRange("threshold", snap.options.threshold); showRange("voiceSim", snap.options.voice_sim); }
  if (!info || !snap) return;
  // авто – сколько выбрал бы сам процессор; дальше – до всех потоков машины
  const cur = snap.options.threads, n = [4, 6, 8, 12, 16, 24, 32].filter(v => v <= Math.max(info.cpu_total, info.cpu_threads));
  for (const v of [info.cpu_threads, cur]) if (v && !n.includes(v)) n.push(v);
  choice("threads", [{id: 0, text: T`Авто – ${info.cpu_threads}`}, ...n.sort((a, b) => a - b).map(v => ({id: v, text: String(v)}))], cur, {pick: threads => setOptions({threads})});
  const slow = info.cpu_hybrid && cur > info.cpu_threads;   // авто – потоки производительных ядер
  $("threadsSay").textContent = slow ? T("С энергоэффективными ядрами распознавание может значительно замедлиться") : T("Обычно быстрее всего «Авто»");
  $("threadsSay").classList.toggle("warn", slow);
}
for (const [id, key] of [["threshold", "threshold"], ["voiceSim", "voice_sim"]]) {
  $(id).oninput = () => showRange(id);
  $(id).onchange = () => setOptions({[key]: +$(id).value});
}
