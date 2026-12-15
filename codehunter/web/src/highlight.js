// A very small syntax colouring for the code shown in the dashboard. It colours one line at a time (keywords, strings,
// comments, numbers, the names after def/class/function). It is not a parser: it only has to make code easier to read.

const PY = new Set(("and as assert async await break class continue def del elif else except finally for from global if import in is lambda "
  + "nonlocal not or pass raise return try while with yield None True False self").split(" "));
const JS = new Set(("async await break case catch class const continue default delete do else export extends finally for from function if import "
  + "in instanceof let new of return static super switch this throw try typeof var void while with yield null true false undefined").split(" "));

const LANGS = {
  py: { kw: PY, comment: "#" },
  js: { kw: JS, comment: "//" }, jsx: { kw: JS, comment: "//" }, ts: { kw: JS, comment: "//" }, tsx: { kw: JS, comment: "//" }, mjs: { kw: JS, comment: "//" },
};

export const languageOf = (path) => LANGS[(path.split(".").pop() || "").toLowerCase()] || null;

export function tokenize(line, lang) {
  if (!lang) return [[null, line]];
  const out = [];
  const re = /("(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?|`(?:[^`\\]|\\.)*`?)|(\b\d[\d_.]*\b)|([A-Za-z_$][\w$]*)/g;
  let last = 0, prev = "", m;
  const commentAt = (from) => {
    const i = line.indexOf(lang.comment, from);
    return i;
  };
  while ((m = re.exec(line)) !== null) {
    const c = commentAt(last);
    if (c !== -1 && c < m.index) { break; }                // a comment starts before this token: the rest of the line is comment
    if (m.index > last) out.push([null, line.slice(last, m.index)]);
    const [text, str, num, word] = m;
    if (str) out.push(["str", text]);
    else if (num) out.push(["num", text]);
    else if (lang.kw.has(word)) out.push(["kw", text]);
    else if (prev === "def" || prev === "class" || prev === "function") out.push(["fn", text]);
    else out.push([null, text]);
    if (word) prev = word; else if (str || num) prev = "";
    last = m.index + text.length;
    // a "#" or "//" inside a string is part of the string: the regex above already swallowed it
  }
  const c = commentAt(last);
  if (c !== -1) {
    if (c > last) out.push([null, line.slice(last, c)]);
    out.push(["com", line.slice(c)]);
  } else if (last < line.length) {
    out.push([null, line.slice(last)]);
  }
  return out.length ? out : [[null, line]];
}
