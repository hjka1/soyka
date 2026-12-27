// Язык окна. Фразы в коде – по-русски, они же ключи словаря en.js: T("Готово"), T`Удалить голос «${имя}»?` (ключ – «Удалить голос «{}»?»).
// Сообщения программы приходят по-русски, их переводит tr() – по тем же ключам, где {} – любой текст.
// Новая фраза без перевода остаётся русской; tests/test_ui_english.py такие находит.
const LANG = document.documentElement.lang === "en" ? "en" : "ru", EN = {};
const LOCALE = LANG === "en" ? "en-US" : "ru-RU";
const i18n = (() => {
  const cyr = /[а-яё]/i, fill = (t, v) => { let i = 0; return t.replace(/\{(\d?)\}/g, (_, n) => v[n ? n - 1 : i++]); };
  const find = key => { const k = key.trim(), t = EN[k]; return t === undefined ? undefined : key.replace(k, () => t); };   // пробелы по краям – как были
  function T(s, ...v) {
    const key = typeof s === "string" ? s : s.join("{}"), t = LANG === "en" ? find(key) : undefined;
    return typeof s === "string" ? t ?? s : fill(t ?? key, v);
  }
  let shapes = null;   // фразы с {} – от самых подробных: «{} – ничего не переименовано» позже, чем «Нет прав менять «{}» в этой папке»
  function whole(s) {
    const t = find(s);
    if (t !== undefined) return t;
    shapes ??= Object.entries(EN).filter(([k]) => k.includes("{") && k.replace(/\{\}|[^а-яё]/gi, "").length > 1).sort((a, b) => b[0].length - a[0].length)
      .map(([k, t]) => [new RegExp("^" + k.split("{}").map(x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("([^]*?)") + "$"), t]);
    for (const [re, t] of shapes) { const m = re.exec(s); if (m) return fill(t, m.slice(1).map(tr)); }
  }
  function tr(s) {   // сообщение может быть из нескольких: «Добавлены: a.m4a. Не найден: b.m4a», «модель X, модели разметки голоса»
    if (LANG !== "en" || typeof s !== "string" || !cyr.test(s)) return s;
    const cut = (sep, ok) => {
      for (let i = s.indexOf(sep); i > 0; i = s.indexOf(sep, i + 1)) {
        const head = s.slice(0, i), rest = s.slice(i + sep.length), a = cyr.test(head) ? whole(head) : sep === ". " || ok ? head : undefined, b = a !== undefined && tr(rest);
        if (a !== undefined && (ok || b !== rest)) return a + sep + b;
      }
    };
    return cut(". ") ?? cut("; ") ?? cut(", ") ?? whole(s) ?? cut(": ", true) ?? s;   // после двоеточия – причина, она может быть и от Windows
  }
  function page() {   // надписи самой страницы: здесь ещё нет ни записей, ни имён
    const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) if (!w.currentNode.parentNode.closest("script") && cyr.test(w.currentNode.data)) w.currentNode.data = T(w.currentNode.data);
    for (const a of ["aria-label", "data-tip", "placeholder"]) document.querySelectorAll(`[${a}]`).forEach(e => e.setAttribute(a, T(e.getAttribute(a))));
  }
  return {T, tr, page};
})();
const {T, tr} = i18n;
const clock = d => d.toLocaleTimeString(LOCALE, {hour: "numeric", minute: "2-digit"});   // 20:43, по-английски – 8:43 PM
