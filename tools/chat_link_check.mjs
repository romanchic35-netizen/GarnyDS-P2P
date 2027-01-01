// Проверка разбора ссылок в сообщениях чата (та же логика, что в app.js).
// Запуск: node tools/chat_link_check.mjs
const CHAT_LINK_RE = /(?:https?:\/\/|www\.)(?:(?!https?:\/\/|www\.)[^\s<>"'`])+/gi;
const CHAT_LINK_TAIL_RE = /[.,;:!?)\]}»"'\u2026]+$/;

function splitText(text) {
  const value = String(text == null ? "" : text);
  const parts = [];
  if (!value) {
    return parts;
  }
  const re = new RegExp(CHAT_LINK_RE.source, CHAT_LINK_RE.flags);
  let index = 0;
  let match = re.exec(value);
  while (match) {
    const trimmed = String(match[0] || "").replace(CHAT_LINK_TAIL_RE, "");
    if (trimmed) {
      const href = /^www\./i.test(trimmed) ? "https://" + trimmed : trimmed;
      if (match.index > index) {
        parts.push({ text: value.slice(index, match.index) });
      }
      parts.push({ link: href, label: trimmed });
      index = match.index + trimmed.length;
    }
    match = re.exec(value);
  }
  if (index < value.length) {
    parts.push({ text: value.slice(index) });
  }
  return parts;
}

const cases = [
  ["смотри https://example.com/a?b=1 и всё", [
    { text: "смотри " },
    { link: "https://example.com/a?b=1", label: "https://example.com/a?b=1" },
    { text: " и всё" },
  ]],
  ["ссылка (https://example.com/page).", [
    { text: "ссылка (" },
    { link: "https://example.com/page", label: "https://example.com/page" },
    { text: ")." },
  ]],
  ["www.site.ru — коротко", [
    { link: "https://www.site.ru", label: "www.site.ru" },
    { text: " — коротко" },
  ]],
  ["<img src=x onerror=\"window.__gdsXss=1\">", [
    { text: "<img src=x onerror=\"window.__gdsXss=1\">" },
  ]],
  ["javascript:alert(1) и data:text/html,x", [
    { text: "javascript:alert(1) и data:text/html,x" },
  ]],
  ["две: http://a.ru,https://b.ru;", [
    { text: "две: " },
    { link: "http://a.ru", label: "http://a.ru" },
    { text: "," },
    { link: "https://b.ru", label: "https://b.ru" },
    { text: ";" },
  ]],
  ["без ссылок", [{ text: "без ссылок" }]],
  ["", []],
];

let failed = 0;
for (const [input, expected] of cases) {
  const got = splitText(input);
  const ok = JSON.stringify(got) === JSON.stringify(expected);
  console.log((ok ? "OK   " : "FAIL ") + JSON.stringify(input) + " -> " + JSON.stringify(got));
  if (!ok) {
    failed += 1;
    console.log("     ждали: " + JSON.stringify(expected));
  }
}
console.log("");
console.log("ИТОГ: " + (failed ? "провалов " + failed : "всё ок"));
process.exit(failed ? 1 : 0);
