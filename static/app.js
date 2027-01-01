"use strict";
const $ = id => document.getElementById(id);
const viewer = $("viewer");
const narrow = matchMedia("(max-width: 800px)");
const touch = matchMedia("(pointer: coarse)").matches;  // finger is the main pointer

let articles = [];
let notes = [];
let articleId = "";
let selection = null;      // { text, context, start, end, noteId?, aiNote }
let controller = null;     // cancels the running AI request
let openSeq = 0;           // ignores slow loads of an article no longer wanted

// The zhuyin font picks readings with invisible codes (U+E0100 to U+E01EF).
// Remove them from anything sent to the server or exported.
const clean = t => t.replace(/[\u{E0100}-\u{E01EF}]/gu, "").trim();

// The server rejects longer fields. Never cut a character in half.
const clip = (t, max) => t.slice(0, max).replace(/[\uD800-\uDBFF]$/, "");

function status(message) { $("status").textContent = message; }

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// ---------- server ----------
async function api(path, options = {}) {
  // With this header IAP answers 401 (not a redirect) once the session expires,
  // and the backend requires it on writes as a CSRF guard.
  const res = await fetch(path, {
    ...options,
    headers: { "X-Requested-With": "XMLHttpRequest", ...options.headers }
  });
  if (res.status === 401) throw new Error("Session expired. Reload the page.");
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `HTTP ${res.status}`);
  }
  return res;
}
const json = (method, body) => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
});
const guard = fn => async (...args) => {
  try { await fn(...args); } catch (err) { status(err.message); }
};

// ---------- articles ----------
async function loadArticles(selectId) {
  articles = await (await api("/api/articles")).json();
  $("articleSelect").replaceChildren(
    new Option(articles.length ? "Choose an article" : "No articles yet", ""),
    ...articles.map(a => new Option(a.title, a.id)));
  await openArticle(selectId || "");
}

async function openArticle(id) {
  const seq = ++openSeq;
  if (!articles.some(a => a.id === id)) id = "";
  articleId = "";
  clearSelection();
  $("articleSelect").value = id;
  $("deleteArticleBtn").disabled = !id;
  viewer.srcdoc = "";
  if (!id) return;
  status("Loading...");
  const html = await (await api(`/api/articles/${id}`)).text();
  if (seq !== openSeq) return;
  viewer.onload = () => {
    if (seq !== openSeq) return;
    articleId = id;
    styleArticle();
    bindSelection();
    notes.filter(n => n.articleId === id).forEach(paint);
    status("");
  };
  viewer.srcdoc = html;
  try { localStorage.setItem("lastArticle", id); } catch {}
}

$("fileInput").onchange = guard(async e => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  if (file.size > 30 * 1024 * 1024) return status("File is over 30 MB.");
  status("Uploading...");
  const form = new FormData();
  form.append("file", file);
  const saved = await (await api("/api/articles", { method: "POST", body: form })).json();
  await loadArticles(saved.id);
});

$("articleSelect").onchange = guard(e => openArticle(e.target.value));

$("deleteArticleBtn").onclick = guard(async () => {
  const a = articles.find(x => x.id === $("articleSelect").value);
  if (!a || !confirm(`Delete "${a.title}"? Highlights are kept.`)) return;
  await api(`/api/articles/${a.id}`, { method: "DELETE" });
  await loadArticles();
});

// ---------- appearance ----------
function styleArticle() {
  const doc = viewer.contentDocument;
  if (!doc?.body) return;
  let style = doc.getElementById("reader-style");
  if (!style) {
    style = doc.createElement("style");
    style.id = "reader-style";
    doc.head.append(style);
  }
  const css = getComputedStyle(document.body);
  style.textContent = `
    html, body { background:${css.getPropertyValue("--bg")} !important;
      color:${css.getPropertyValue("--fg")} !important; }
    body { font-size:${$("sizeRange").value}pt !important; max-width:34em !important;
      margin:0 auto !important; padding:1em 1em 5em !important; line-height:1.9 !important; }
    p, li { text-align:left !important; }
    img { max-width:100% !important; height:auto; }
    mark.user-hl { background:${css.getPropertyValue("--hl")}; color:inherit; border-radius:3px; }
    ${touch ? `
    html { -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
    ::highlight(reader-selection) { background:${css.getPropertyValue("--accent")}; color:#fff; }` : ""}`;
}
$("sizeRange").oninput = styleArticle;
$("themeSelect").onchange = e => { document.body.dataset.theme = e.target.value; styleArticle(); };
$("panelBtn").onclick = () => document.body.classList.toggle("no-panel");

function showPane(id) {
  document.body.classList.remove("no-panel");
  document.querySelectorAll(".tabs button").forEach(b =>
    b.classList.toggle("active", b.dataset.tab === id));
  document.querySelectorAll(".pane").forEach(p => p.hidden = p.id !== id);
}
document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => showPane(b.dataset.tab));

// ---------- selection ----------
const BLOCKS = "p, li, blockquote, figcaption, h1, h2, h3, h4";

function clearSelection() {
  controller?.abort();
  selection = null;
  $("actionBar").hidden = true;
  $("selectedPreview").textContent = "Select text in the article.";
  $("aiOutput").textContent = "The answer will appear here.";
}

function bindSelection() {
  const doc = viewer.contentDocument;
  if (touch) return bindTouch(doc);
  let timer;
  doc.addEventListener("selectionchange", () => {
    clearTimeout(timer);
    timer = setTimeout(() => readSelection(doc), 350);
  });
}

function readSelection(doc) {
  if (doc !== viewer.contentDocument) return;
  const sel = doc.getSelection();
  const text = sel.rangeCount ? clean(sel.toString()) : "";
  if (!text) { $("actionBar").hidden = true; return; }
  choose(doc, sel.getRangeAt(0), text);
}

function choose(doc, range, text) {
  const before = doc.createRange();
  before.selectNodeContents(doc.body);
  before.setEnd(range.startContainer, range.startOffset);
  const start = before.toString().length;
  let end = start + range.toString().length;
  // Keep a character and its invisible reading code together
  const tail = doc.body.textContent.slice(end).match(/^[\u{E0100}-\u{E01EF}]/u);
  if (tail) end += tail[0].length;

  $("actionBar").hidden = false;
  if (selection && selection.start === start && selection.end === end) return;

  const node = range.commonAncestorContainer;
  const parent = node.nodeType === 1 ? node : node.parentElement;
  const block = parent.closest(BLOCKS);
  controller?.abort();
  selection = { text, context: block ? clean(block.textContent) : text, start, end, aiNote: "" };
  $("selectedPreview").textContent = text;
  $("aiOutput").textContent = "The answer will appear here.";
}

// ---------- touch selection ----------
// A long press normally starts the phone's own selection, whose toolbar and search
// panel cover ours. So on touch screens the article is not selectable and we do it
// here: tap for a word, hold and slide for a passage.
//
// Words come from CC-CEDICT, because Chrome on Android splits Chinese into single
// characters. The browser's own splitter handles other scripts.
let words = new Set(), longestWord = 1;
async function loadWords() {
  const list = (await (await api("/words.txt")).text()).split("\n");
  longestWord = Math.max(...new Set(list.map(w => w.length)));
  words = new Set(list);
}
const segmenter = window.Intl?.Segmenter && new Intl.Segmenter("zh-Hant", { granularity: "word" });

// The characters of a text node, each with any invisible reading codes after it
const units = node => [...node.data.matchAll(/.[\u{E0100}-\u{E01EF}]*/gsu)].map(m =>
  ({ node, start: m.index, end: m.index + m[0].length, char: clean(m[0]) || " " }));

function rangeOver(doc, first, last) {
  const range = doc.createRange();
  range.setStart(first.node, first.start);
  range.setEnd(last.node, last.end);
  return range;
}

// The character under a finger. `near` also accepts the closest one.
function unitAt(doc, x, y, near) {
  const caret = doc.caretPositionFromPoint?.(x, y);
  const old = caret ? null : doc.caretRangeFromPoint?.(x, y);
  const node = caret?.offsetNode ?? old?.startContainer;
  const offset = caret?.offset ?? old?.startOffset;
  if (node?.nodeType !== 3) return null;
  const all = units(node);
  const i = all.findIndex(u => offset < u.end);
  // The caret goes to the nearer edge, so the finger may be on the character before it
  const options = [all[i < 0 ? all.length - 1 : i], all[i - 1]].filter(Boolean);
  const slack = 8;
  const hit = options.find(u => [...rangeOver(doc, u, u).getClientRects()].some(r =>
    x >= r.left && x <= r.right && y >= r.top - slack && y <= r.bottom + slack));
  return hit || (near ? options[0] : null);
}

// Characters that are often words by themselves
const SMALL_WORDS = new Set("的了是在不我你您他她它們這那就也都和與及或把被讓給對從向到於以而但又再還很會能要可有沒個著過得地之其所為");

// Split Chinese characters into the fewest words, as [from, to] positions. On a tie,
// prefer leaving only small words on their own: 研究/生命, not 研究生/命.
function splitWords(chars) {
  const best = [{ cost: 0 }];   // best[n]: the best split of the first n characters
  for (let to = 1; to <= chars.length; to++) {
    for (let from = Math.max(0, to - longestWord); from < to; from++) {
      const single = to - from === 1;
      if (!single && !words.has(chars.slice(from, to).join(""))) continue;
      const cost = best[from].cost + 1000 + (single && !SMALL_WORDS.has(chars[from]) ? 1 : 0);
      if (!best[to] || cost < best[to].cost) best[to] = { cost, from };
    }
  }
  const found = [];
  for (let to = chars.length; to; to = best[to].from) found.unshift([best[to].from, to]);
  return found;
}

// The word around a character, or null for punctuation and spaces
function wordAround(doc, unit) {
  const block = unit.node.parentElement.closest(BLOCKS) || unit.node.parentElement;
  const walker = doc.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  const all = [];
  while (walker.nextNode()) all.push(...units(walker.currentNode));
  const index = all.findIndex(u => u.node === unit.node && u.start === unit.start);
  if (!/[\p{L}\p{N}]/u.test(unit.char)) return null;
  const isHan = i => /\p{Script=Han}/u.test(all[i]?.char ?? "");
  if (words.size && isHan(index)) {
    let from = index, to = index + 1;
    while (isHan(from - 1)) from--;
    while (isHan(to)) to++;
    const [a, b] = splitWords(all.slice(from, to).map(u => u.char))
      .find(([, end]) => index < from + end);
    return rangeOver(doc, all[from + a], all[from + b - 1]);
  }
  if (!segmenter) return rangeOver(doc, unit, unit);
  let pos = 0;
  for (const { segment } of segmenter.segment(all.map(u => u.char).join(""))) {
    const next = pos + [...segment].length;
    if (index < next) return rangeOver(doc, all[pos], all[next - 1]);
    pos = next;
  }
  return null;
}

function showTouched(doc, range) {
  const { CSS, Highlight } = doc.defaultView;
  if (range) CSS.highlights?.set("reader-selection", new Highlight(range));
  else CSS.highlights?.delete("reader-selection");
}

function bindTouch(doc) {
  const HOLD_MS = 350, MOVE_PX = 10;
  let timer, from, anchor, range;   // anchor: the word where the finger was held

  const finish = () => {
    const text = range ? clean(range.toString()) : "";
    showTouched(doc, text ? range : null);
    if (text) choose(doc, range, text); else $("actionBar").hidden = true;
  };
  const stop = () => { clearTimeout(timer); anchor = null; };

  doc.addEventListener("click", e => {
    if (e.target.closest?.("a[href]")) return;
    const unit = unitAt(doc, e.clientX, e.clientY);
    range = unit && wordAround(doc, unit);
    finish();
  });
  doc.addEventListener("touchstart", e => {
    stop();
    if (e.touches.length > 1) return;
    from = e.touches[0];
    timer = setTimeout(() => {
      const unit = unitAt(doc, from.clientX, from.clientY);
      if (!unit) return;
      anchor = range = wordAround(doc, unit) || rangeOver(doc, unit, unit);
      $("actionBar").hidden = true;
      showTouched(doc, range);
    }, HOLD_MS);
  }, { passive: true });
  doc.addEventListener("touchmove", e => {
    const at = e.touches[0];
    if (!anchor) {   // moving before the hold is a scroll
      if (Math.hypot(at.clientX - from.clientX, at.clientY - from.clientY) > MOVE_PX) clearTimeout(timer);
      return;
    }
    e.preventDefault();   // keep the page still while selecting
    const unit = unitAt(doc, at.clientX, at.clientY, true);
    if (!unit) return;
    const here = rangeOver(doc, unit, unit);
    range = anchor.cloneRange();
    if (here.compareBoundaryPoints(Range.START_TO_START, range) < 0)
      range.setStart(here.startContainer, here.startOffset);
    if (here.compareBoundaryPoints(Range.END_TO_END, range) > 0)
      range.setEnd(here.endContainer, here.endOffset);
    showTouched(doc, range);
  }, { passive: false });
  doc.addEventListener("touchend", e => {
    if (anchor) { e.preventDefault(); finish(); }   // no click after a hold
    stop();
  }, { passive: false });
  doc.addEventListener("touchcancel", () => { if (anchor) finish(); stop(); });
  doc.addEventListener("contextmenu", e => e.preventDefault());
}

// The phone's own Copy is not available there, so offer one
$("copyBtn").hidden = !touch;
$("copyBtn").onclick = guard(async () => {
  await navigator.clipboard.writeText(selection.text);
  status("Copied.");
});

// Tapping the action bar must not drop the selection first
$("actionBar").onpointerdown = e => e.preventDefault();

// ---------- dictionary and AI ----------
async function explain(action) {
  const target = selection;
  if (!target) return;
  $("actionBar").hidden = true;
  showPane("aiPane");
  controller?.abort();
  const mine = controller = new AbortController();
  const out = $("aiOutput");
  out.textContent = "Thinking...";
  try {
    const res = await api("/api/explain", {
      ...json("POST", {
        action,
        text: clip(target.text, 1000),
        context: clip(target.context, 4000)
      }),
      signal: mine.signal
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let answer = "";
    while (true) {
      const { value, done } = await reader.read();
      answer += decoder.decode(value, { stream: !done });
      if (mine !== controller) return;
      out.textContent = answer;
      if (done) break;
    }
    target.aiNote = answer;
    const note = notes.find(n => n.id === target.noteId);
    if (note) await putNote({ ...note, aiNote: clip(answer, 20000) });
  } catch (err) {
    if (err.name !== "AbortError") out.textContent = `Error: ${err.message}`;
  }
}
document.querySelectorAll("[data-action]").forEach(b => b.onclick = () => explain(b.dataset.action));

// ---------- highlights ----------
// Stored as character positions, so they survive a reload and can span paragraphs
function paint({ start, end, id }) {
  const doc = viewer.contentDocument;
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
  const pieces = [];
  let pos = 0, node;
  while ((node = walker.nextNode())) {
    const next = pos + node.length;
    if (next > start && pos < end && node.data.trim())
      pieces.push([node, Math.max(0, start - pos), Math.min(node.length, end - pos)]);
    pos = next;
  }
  for (const [textNode, from, to] of pieces) {
    const range = doc.createRange();
    range.setStart(textNode, from);
    range.setEnd(textNode, to);
    const mark = doc.createElement("mark");
    mark.className = "user-hl";
    mark.dataset.note = id;
    range.surroundContents(mark);
  }
}
function unpaint(id) {
  viewer.contentDocument?.querySelectorAll(`mark[data-note="${id}"]`).forEach(m => {
    const parent = m.parentNode;
    m.replaceWith(...m.childNodes);
    parent.normalize();
  });
}

async function putNote(note) {
  const { id, ...body } = note;
  await api(`/api/notes/${id}`, json("PUT", body));
  const i = notes.findIndex(n => n.id === id);
  if (i < 0) notes.unshift(note); else notes[i] = note;
  renderNotes();
}

$("highlightBtn").onclick = guard(async () => {
  const target = selection;
  if (!target || target.noteId || !articleId) return;
  const article = articles.find(a => a.id === articleId);
  const note = {
    id: crypto.randomUUID(), articleId, source: article.title,
    start: target.start, end: target.end,
    quote: clip(target.text, 20000), context: clip(target.context, 4000),
    aiNote: clip(target.aiNote, 20000),
    createdAt: new Date().toISOString()
  };
  target.noteId = note.id;
  $("actionBar").hidden = true;
  try {
    await putNote(note);
  } catch (err) {
    delete target.noteId;
    throw err;
  }
  if (articleId === note.articleId) paint(note);
  viewer.contentDocument.getSelection().removeAllRanges();
  if (touch) showTouched(viewer.contentDocument, null);
});

function renderNotes() {
  $("noteCount").textContent = notes.length;
  $("notesPane").replaceChildren(...notes.map(n => {
    const card = el("div", "box");
    card.append(el("div", "quote", n.quote));
    if (n.aiNote) card.append(el("div", "", n.aiNote));
    const meta = el("div", "meta");
    const del = el("button", "", "Delete");
    del.onclick = guard(async () => {
      await api(`/api/notes/${n.id}`, { method: "DELETE" });
      notes = notes.filter(x => x.id !== n.id);
      if (selection?.noteId === n.id) delete selection.noteId;
      unpaint(n.id);
      renderNotes();
    });
    meta.append(el("span", "", `${n.source} · ${new Date(n.createdAt).toLocaleDateString("sv")}`), del);
    card.append(meta);
    return card;
  }));
}

$("exportBtn").onclick = () => {
  if (!notes.length) return status("No highlights yet.");
  const md = notes.map(n =>
    `## ${n.quote}\n- Source: ${n.source}\n- Context: ${n.context}` +
    (n.aiNote ? `\n\n${n.aiNote}` : "")).join("\n\n---\n\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([`# Reading Notes\n\n${md}\n`], { type: "text/markdown" }));
  a.download = "reading_notes.md";
  a.click();
  URL.revokeObjectURL(a.href);
};

// ---------- start ----------
guard(async () => {
  if (touch) loadWords().catch(() => {});   // without it, taps use the browser's splitter
  if (narrow.matches) document.body.classList.add("no-panel");
  notes = await (await api("/api/notes")).json();
  notes.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  renderNotes();
  let last = "";
  try { last = localStorage.getItem("lastArticle") || ""; } catch {}
  await loadArticles(last);
})();
