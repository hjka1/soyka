"use strict";
// Плеер внизу: слушать запись из очереди и реплику в правках. Звук отдаёт программа по http (Range – перемотка);
// не заиграл формат – просим перекодированный.
const audioEl = $("audio"), plBox = $("player");
const noPl = {id: null, name: "", converted: false, seeking: false, stopAt: null, byReview: false};   // byReview – открыт правками, его не слушали
let pl = {...noPl};
const waves = new Map();   // id -> рисунок громкости; "" – ещё считается или не вышло: лента ровная
let waveAt = -1e9;         // когда он пришёл: листья вырастают
async function loadWave(id) {
  if (waves.has(id)) return;
  waves.set(id, "");
  const w = await api.wave(id).catch(() => "");   // прежняя программа рисунка не даёт
  if (!w) return void waves.delete(id);
  waves.set(id, w);
  if (pl.id !== id) return;
  waveAt = performance.now();
  (function rise() { drawStrip(); if (pl.id === id && performance.now() - waveAt < 700) requestAnimationFrame(rise); else drawStrip(); })();
}
const rateText = r => String(+(+r).toFixed(2)).replace(".", LANG === "en" ? "." : ",") + "×";
const plFill = k => k.style.setProperty("--p", (k.max > 0 ? k.value / k.max * 100 : 0) + "%");

// ---------------------------------------------------------------- скорость и громкость: запоминаются
function setRate(r, save = true) {
  r = Math.max(0.5, Math.min(2, Math.round(+r * 20) / 20)) || 1;
  audioEl.playbackRate = audioEl.defaultPlaybackRate = r; $("plRate").textContent = rateText(r);
  if (save) localStorage.setItem("soyka-rate", String(r));
}
setRate(localStorage.getItem("soyka-rate") || 1, false);
$("plRate").onclick = e => {   // список частых скоростей, над ним точный ползунок с шагом 0,05
  const b = e.currentTarget, rate = audioEl.defaultPlaybackRate;
  soykaUI.pop(b, [.5, .75, 1, 1.25, 1.5, 1.75, 2].map(r => ({text: rateText(r), rate: r})), {role: "listbox", value: rateText(rate), pick: (t, o) => setRate(o.rate)});
  if (b.getAttribute("aria-expanded") !== "true") return;
  const box = [...document.querySelectorAll(".s-pop:not(.out)")].at(-1), top = document.createElement("div"), h = box.offsetHeight;
  top.className = "rate-top"; top.innerHTML = `<input type="range" class="s-range" min="0.5" max="2" step="0.05" value="${rate}" aria-label="${T`Скорость точно`}"><output></output>`;
  box.prepend(top); box.style.width = "176px"; box.style.maxHeight = "none"; box.style.top = parseFloat(box.style.top) - (box.offsetHeight - h) + "px";
  box.style.left = Math.min(parseFloat(box.style.left), b.getBoundingClientRect().right - box.offsetWidth) + "px";
  const k = top.firstChild, show = () => { k.style.setProperty("--p", (k.value - .5) / 1.5 * 100 + "%"); top.lastChild.textContent = rateText(k.value); };
  show();
  k.oninput = () => { setRate(k.value); show(); box.querySelectorAll(".s-opt").forEach(o => o.setAttribute("aria-selected", String(o.textContent === rateText(k.value)))); };
  k.onkeydown = e => { if (e.key.startsWith("Arrow")) e.stopPropagation(); };   // стрелки двигают ползунок, а не список
  const on = document.activeElement; on.blur(); on.focus({preventScroll: true});
};
let loud = 1;   // уровень до «без звука»
function setVol(v, save = true) {
  v = Math.max(0, Math.min(1, +v));
  audioEl.volume = v; audioEl.muted = v === 0; if (v) loud = v;
  const k = $("plVol"), b = $("plMute"); k.value = v; plFill(k);
  soykaUI.swap(b, v ? "volume-2" : "volume-x"); b.dataset.tip = v ? T("Выключить звук") : T("Включить звук"); b.setAttribute("aria-label", b.dataset.tip);
  if (save) localStorage.setItem("soyka-vol", String(v));
}
$("plVol").oninput = e => setVol(e.target.value);
$("plMute").onclick = () => setVol(audioEl.volume ? 0 : loud);
setVol(localStorage.getItem("soyka-vol") ?? 1, false);

// ---------------------------------------------------------------- что играет
async function playItem(it) { if (pl.id === it.id) togglePlay(); else await loadSource(it, false); }
async function loadSource(it, convert, start = 0, stopAt = null, autoplay = true) {   // autoplay = false – правки открыли: запись наготове, на паузе
  pl = {...noPl, id: it.id, name: it.name, converted: convert, start, stopAt, autoplay};
  plBox.classList.add("loading");
  plSlide(true);
  cutName($("plName"), convert ? T("Готовится звук…") : it.name);
  $("plPos").textContent = ms(start); $("plDur").textContent = ms(it.duration || 0); $("plSeek").max = it.duration || 0; $("plSeek").value = start;
  audioEl.removeAttribute("src"); audioEl.load(); playButtons();
  drawLane();   // в правках – сразу, до ответа программы: иначе мелькнёт крестик и время справа дёрнется
  const mine = pl, r = await api.play_source(it.id, convert);
  if (pl !== mine) return;   // пока готовился, выбрали другую запись
  cutName($("plName"), pl.name);
  if (r.error) { toast(r.error, true); return closePlayer(); }
  audioEl.src = r.url; loadWave(it.id);
  if (start) audioEl.currentTime = start;   // правки: с начала реплики
  audioEl.playbackRate = audioEl.defaultPlaybackRate;
  if (autoplay) audioEl.play().catch(() => {});   // ошибка формата придёт событием error
  drawLane();
}
function togglePlay() { if (!pl.id) return; pl.stopAt = null; pl.byReview = false; audioEl.paused ? audioEl.play().catch(() => {}) : audioEl.pause(); }
async function playRange(id, a, b) {   // правки: реплика записи с a по b секунд
  const it = snap && snap.items.find(x => x.id === id);
  if (!it) return toast(T("Записи больше нет в очереди"));
  if (pl.id === id && audioEl.getAttribute("src") && !plBox.classList.contains("loading")) {
    pl.stopAt = b; audioEl.currentTime = a; audioEl.play().catch(() => {}); return;
  }
  await loadSource(it, false, a, b);
}
function closePlayer() {
  pl = {...noPl}; audioEl.pause(); audioEl.removeAttribute("src"); audioEl.load(); playButtons(); drawLane();
  plSlide(false);
}
// плеер выезжает снизу и уезжает вниз – всегда с того места, где он сейчас: передумать можно на полпути
let plGoing = null;   // уезжает: открыли снова – разворачивается, а не доезжает до конца и не выскакивает целиком
function plSlide(on) {
  const going = !!plGoing;
  if (on ? plBox.hidden === false && !going : plBox.hidden || going) return;
  // плашка с кнопками очереди поднимается над плеером и опускается обратно
  const foot = $("foot"), was = foot.offsetTop;
  $("t-queue").classList.toggle("hears", on);
  if (was && foot.offsetTop && !$("t-queue").hidden) soykaUI.settle(foot, was + soykaUI.shiftOf(foot) - foot.offsetTop);
  const c = getComputedStyle(plBox), from = plBox.hidden ? ["translateY(40px)", 0] : [c.transform === "none" ? "none" : c.transform, +c.opacity];
  plGoing = null; plBox.getAnimations().forEach(a => a.cancel());
  plBox.hidden = false;
  if (on) { soykaUI.move(plBox, {transform: [from[0], "none"], opacity: [from[1], 1]}, {duration: 350, easing: soykaUI.ease("spring")}); return; }
  const a = plGoing = soykaUI.move(plBox, {transform: [from[0], "translateY(40px)"], opacity: [from[1], 0]}, {duration: 180, easing: soykaUI.ease("ease-out"), fill: "forwards"});
  // перенос под очередь обрывает анимацию – спрятать всё равно
  const hide = () => { if (plGoing !== a) return; plGoing = null; if (!pl.id) plBox.hidden = true; a.cancel(); };
  a.finished.then(hide, hide);
}
const playing = () => !!pl.id && !!audioEl.getAttribute("src") && !audioEl.paused;
function markPlay(b, me, still) {   // кнопка у записи: still – только что нарисована, без перехода
  const on = me && playing(), name = on ? "pause" : "play";
  b.classList.toggle("on", me);
  if (still) b.innerHTML = I(name, "solid"); else soykaUI.swap(b, name, "solid");
  b.dataset.tip = on ? T("Пауза") : T("Слушать");
}
function playButtons() {
  const on = playing(), b = $("plPlay");
  soykaUI.swap(b, on ? "pause" : "play", "solid"); b.dataset.tip = on ? T("Пауза, пробел") : T("Слушать, пробел"); b.setAttribute("aria-label", on ? T("Пауза") : T("Слушать"));
  for (const [id, e] of rows) { const p = e.querySelector("[data-do=play]"); if (p) markPlay(p, id === pl.id); }
}
function syncPlayer() {   // запись убрали или файла не стало – плеер закрывается; переименовали – новое имя
  if (!pl.id) return;
  const it = snap.items.find(x => x.id === pl.id);
  if (!it || it.state === "missing") return closePlayer();
  if (it.name !== pl.name) { pl.name = it.name; cutName($("plName"), it.name); }
}

// ---------------------------------------------------------------- звук и ползунок
const sayPos = sec => { const t = hm(sec); if ($("plPos").textContent !== t) $("plPos").textContent = t; };
function drawPos(sec) { $("plSeek").value = sec; sayPos(sec); drawStrip(sec); }
function drawStrip(sec = +$("plSeek").value) { if (pl.id && tabNow !== "t-rec") glass.lane($("lane"), sec, audioEl.duration || +$("plSeek").max || 0, laneTalk, waves.get(pl.id), calmNow() ? 1 : (performance.now() - waveAt) / 700); }   // laneTalk – в правках: кто когда говорит, app.js
audioEl.addEventListener("loadedmetadata", () => { plBox.classList.remove("loading"); $("plSeek").max = audioEl.duration || 0; $("plDur").textContent = ms(audioEl.duration); drawLane(); });
function hearNow() {   // ход звука: по событию плеера и чаще – из общего хода окна (beat, app.js)
  if (pl.stopAt != null && audioEl.currentTime >= pl.stopAt) { pl.stopAt = null; audioEl.pause(); }
  for (const x of rvs.values()) if (x.rec === pl.id && x.onTime) x.onTime(audioEl.currentTime);   // правки этой записи открыты – подсветить реплику
  if (pl.id && !pl.seeking) drawPos(audioEl.currentTime);
}
audioEl.addEventListener("timeupdate", hearNow);
for (const ev of ["play", "pause", "ended"]) audioEl.addEventListener(ev, playButtons);
audioEl.addEventListener("error", () => {
  if (!pl.id || !audioEl.getAttribute("src")) return;
  const it = snap.items.find(x => x.id === pl.id);
  if (it && !pl.converted) { const by = pl.byReview; loadSource(it, true, pl.start, pl.stopAt, pl.autoplay !== false); pl.byReview = by; }   // кодек внутри файла окну незнаком – через ffmpeg
  else { toast(T("Запись не воспроизводится"), true); closePlayer(); }
});
const seekTo = sec => { if (pl.id && isFinite(audioEl.duration)) { pl.stopAt = null; audioEl.currentTime = Math.max(0, Math.min(audioEl.duration, sec)); drawPos(audioEl.currentTime); } };
$("plSeek").addEventListener("input", e => { pl.seeking = true; sayPos(+e.target.value); drawStrip(); });
new ResizeObserver(() => drawStrip()).observe($("lane"));
$("plSeek").addEventListener("change", e => { pl.seeking = false; pl.byReview = false; seekTo(+e.target.value); if (laneTalk) rv.ed.reach(+e.target.value); });   // в правках – показать и реплику
$("plPlay").onclick = togglePlay;
$("plClose").onclick = closePlayer;
document.querySelectorAll("[data-skip]").forEach(b => b.onclick = () => seekTo(audioEl.currentTime + +b.dataset.skip));
document.addEventListener("keydown", e => {   // пробел – пауза, если не печатают в поле и не стоят на кнопке
  if (e.code !== "Space" || !pl.id || e.repeat || tabNow === "t-rec" || document.querySelector("dialog[open]")) return;
  const t = e.target, tag = t.tagName;
  if (t.closest(".find,.s-pop")) return;   // окно «Найти и заменить»: пробел – его галочкам и кнопкам
  if (t.isContentEditable || tag === "TEXTAREA" || tag === "SELECT" || (tag === "INPUT" && t.type !== "range" && t.type !== "checkbox")) return;
  if (tabNow === "t-queue" && t.closest("button,input[type=checkbox]") && !t.closest("#player")) return;   // кнопка в фокусе – нажать её
  e.preventDefault();
  togglePlay();
});
plBox.dataset.ready = "1";   // app.js рисует ленту говорящих, только когда весь плеер уже объявлен
