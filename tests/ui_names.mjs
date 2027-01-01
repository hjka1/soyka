// Имена в коде окна, которые нигде не объявлены: node --expose-internals ui_names.mjs <папка ui> <ru или en>. Ответ – JSON для test_ui_names.py
// Файлы окна – обычные скрипты с общими именами верхнего уровня. Разбирает их acorn, который лежит внутри node: ставить ничего не нужно.
import {createRequire} from "node:module"; import {readFileSync} from "node:fs"; import path from "node:path"; import {runInNewContext} from "node:vm";
const {parse} = createRequire(import.meta.url)("internal/deps/acorn/acorn/dist/acorn");
const [ui, lang] = process.argv.slice(2), read = name => readFileSync(path.join(ui, name), "utf8");

const scope = (up, fn = false) => ({names: new Set(), up, fn}), shared = scope(null, true), used = [];
let file = "";

function bind(p, to, s) {   // имена из образца: a, {a, b: c}, [a, ...b], a = 1
  if (!p) return;
  if (p.type === "Identifier") to.names.add(p.name);
  else if (p.type === "ObjectPattern") for (const q of p.properties) { if (q.computed) walk(q.key, s); bind(q.value ?? q.argument, to, s); }
  else if (p.type === "ArrayPattern") for (const q of p.elements) bind(q, to, s);
  else if (p.type === "RestElement") bind(p.argument, to, s);
  else if (p.type === "AssignmentPattern") { bind(p.left, to, s); walk(p.right, s); }
}

function walk(n, s) {
  switch (n?.type) {
    case undefined: return;
    case "Identifier": used.push({name: n.name, s, at: `${file}:${n.loc.start.line}`}); return;
    case "VariableDeclaration": {
      let to = s; while (n.kind === "var" && !to.fn) to = to.up;
      for (const d of n.declarations) { bind(d.id, to, s); walk(d.init, s); }
      return;
    }
    case "FunctionDeclaration": case "FunctionExpression": case "ArrowFunctionExpression": {
      if (n.type === "FunctionDeclaration") bind(n.id, s, s);
      const own = scope(s, true);
      if (n.type === "FunctionExpression") bind(n.id, own, own);
      if (n.type !== "ArrowFunctionExpression") own.names.add("arguments");
      for (const p of n.params) bind(p, own, own);
      walk(n.body, own); return;
    }
    case "ClassDeclaration": case "ClassExpression": {
      const own = scope(s);
      bind(n.id, n.type === "ClassDeclaration" ? s : own, s); walk(n.superClass, s); walk(n.body, own); return;
    }
    case "CatchClause": { const own = scope(s); bind(n.param, own, own); walk(n.body, own); return; }
    case "BlockStatement": case "StaticBlock": case "ForStatement": case "ForInStatement": case "ForOfStatement": case "SwitchStatement": s = scope(s, n.type === "StaticBlock"); break;
    case "MemberExpression": walk(n.object, s); if (n.computed) walk(n.property, s); return;
    case "Property": case "MethodDefinition": case "PropertyDefinition": if (n.computed) walk(n.key, s); walk(n.value, s); return;
    case "LabeledStatement": walk(n.body, s); return;
    case "BreakStatement": case "ContinueStatement": case "MetaProperty": return;
    case "UnaryExpression": if (n.operator === "typeof" && n.argument.type === "Identifier") return; break;
    case "AssignmentExpression":   // window.soyka = … – тоже общее имя
      if (n.left.type === "MemberExpression" && !n.left.computed && n.left.object.name === "window") shared.names.add(n.left.property.name);
  }
  for (const v of Object.values(n)) for (const c of Array.isArray(v) ? v : [v]) if (typeof c?.type === "string") walk(c, s);
}

const page = read("app.html"), names = /const FILES = .+?;/s.exec(page)[0].match(/[\w-]+\.js\b/g).filter(n => lang === "en" || n !== "en.js");
const inline = [...page.matchAll(/<script>(.*?)<\/script>/gs)].map(m => ["app.html", "\n".repeat(page.slice(0, m.index).split("\n").length - 1) + m[1]]);
// motion.js – чужая библиотека одной строкой: даёт только имя Motion. Object, Math, undefined и другие имена самого языка – из node
for (const n of ["Motion", ...runInNewContext("Object.getOwnPropertyNames(globalThis)")]) shared.names.add(n);
const files = [...inline, ...names.filter(n => n !== "motion.js").map(n => [n, read(n)])];
for (const [name, code] of files) { file = name; walk(parse(code, {ecmaVersion: "latest", sourceType: "script", locations: true}), shared); }

const known = ({name, s}) => { for (; s; s = s.up) if (s.names.has(name)) return true; return false; };
const missing = {};
for (const u of used) if (!known(u)) (missing[u.name] ??= []).push(u.at);
console.log(JSON.stringify({files: [...new Set(files.map(f => f[0]))], used: used.length, missing}));
