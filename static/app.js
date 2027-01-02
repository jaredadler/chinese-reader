"use strict";
const $ = id => document.getElementById(id);
const viewer = $("viewer");
const narrow = matchMedia("(max-width: 800px)");
const touch = matchMedia("(pointer: coarse)").matches;  // finger is the main pointer

let articles = [];
let notes = [];
let vertical = false;      // columns read from right to left, instead of lines
let articleId = "";        // the article on screen, once it has loaded
let chosenId = "";         // the article marked in the list
let selection = null;      // { text, context, start, end, noteId?, answers }
let controller = null;     // cancels the running AI request
let openSeq = 0;           // ignores slow loads of an article no longer wanted

// The zhuyin font picks readings with invisible codes (U+E0100 to U+E01EF).
// Remove them from anything sent to the server or exported.
const clean = t => t.replace(/[\u{E0100}-\u{E01EF}]/gu, "").trim();

// The server rejects longer fields. Never cut a character in half.
const clip = (t, max) => t.slice(0, max).replace(/[\uD800-\uDBFF]$/, "");

let statusTimer;
function status(message) {   // one ending in "..." stays until the work is done
  clearTimeout(statusTimer);
  $("status").textContent = $("pasteStatus").textContent = message;   // the box covers the first
  if (!message.endsWith("...")) statusTimer = setTimeout(() => status(""), 6000);
}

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

// ---------- reading level ----------
const TESTS = {
  tocfl: ["TOCFL", ["Novice", "A1", "A2", "B1", "B2", "C1", "C2"]],
  hsk: ["HSK", ["1", "2", "3", "4", "5", "6", "7–9"]],
};
// An article's level is the first whose words cover 90% of it
const reached = score => score.covers.findIndex(percent => percent >= 90);
const levelNames = ({ levels }) => levels ? Object.entries(TESTS).map(([test, [name, steps]]) =>
  `${name} ${steps[reached(levels[test])]}`) : [];

function showReadingLevel() {
  const article = articles.find(a => a.id === chosenId), levels = article?.levels;
  $("levelDetails").hidden = !levels;
  if (!levels) return;
  $("levelText").textContent = levelNames(article).join(", ");
  const heading = el("tr");
  for (const [name] of Object.values(TESTS)) {
    const cell = el("th", "", name);
    cell.colSpan = 2;
    heading.append(cell);
  }
  $("levelTable").replaceChildren(heading, ...TESTS.hsk[1].map((_, i) => {
    const row = el("tr");
    for (const [test, [, steps]] of Object.entries(TESTS)) {
      const style = i === reached(levels[test]) ? "reached" : "";
      row.append(el("th", style, steps[i]), el("td", style, `${Math.floor(levels[test].covers[i])}%`));
    }
    return row;
  }));
  $("levelNote").textContent = "Left out, as on no list (mostly names): " + Object.entries(TESTS)
    .map(([test, [name]]) => `${Math.round(levels[test].unlisted)}% for ${name}`).join(", ") + ".";
}

// Articles saved before the app noted these details get theirs now, one at a time
let scoring = false;
async function scoreOldArticles() {
  if (scoring) return;
  scoring = true;
  try {
    for (const { id } of articles.filter(a => a.levels === undefined || a.editable === undefined)) {
      const details = await (await api(`/api/articles/${id}/details`, { method: "POST" })).json();
      const article = articles.find(a => a.id === id);   // the list may have been reloaded
      if (article) Object.assign(article, details);
      renderArticles();
    }
  } catch {   // tried again next time
  } finally { scoring = false; }
}

// ---------- articles ----------
async function loadArticles() {
  articles = await (await api("/api/articles")).json();
  renderArticles();
  scoreOldArticles();
}

function renderArticles() {
  const none = articles.length ? "Choose an article" : "No articles yet";
  $("currentTitle").textContent = articles.find(a => a.id === chosenId)?.title ?? none;
  $("articleList").replaceChildren(...articles.map(a => {
    const row = el("li");
    const open = el("button", "title", a.title);
    open.append(el("small", "", new Date(a.createdAt).toLocaleDateString("sv")));
    open.append(...levelNames(a).map(name => el("span", "level", name)));
    if (a.id === chosenId) open.ariaCurrent = "true";
    open.onclick = guard(async () => {
      if (narrow.matches) setLibrary(false);
      if (a.id !== articleId) await openArticle(a.id);
    });
    const del = el("button", "trash");
    del.ariaLabel = del.title = `Delete "${a.title}"`;
    del.onclick = guard(() => deleteArticle(a));
    row.append(open);
    if (a.editable) {
      const edit = el("button", "edit");
      edit.ariaLabel = edit.title = `Edit "${a.title}"`;
      edit.disabled = reading || saving;
      edit.onclick = guard(() => editArticle(a));
      row.append(edit);
    }
    row.append(del);
    return row;
  }));
  if (!articles.length) $("articleList").append(el("li", "empty", "No articles yet. Upload an .html file, add a Wikipedia link, paste text or read a photo."));
  showReadingLevel();
}

async function openArticle(id, scroll) {
  const seq = ++openSeq;
  if (!articles.some(a => a.id === id)) id = "";
  articleId = "";
  clearSelection();
  chosenId = id;
  renderArticles();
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
    bindScrolling(viewer.contentDocument);
    notes.filter(n => n.articleId === id && n.start !== null).forEach(paint);
    showLevel();
    if (scroll) viewer.contentWindow.scrollTo(...scroll);
    loadWords(viewer.contentDocument).then(setZhuyin).catch(() => {
      if (seq === openSeq && level()) status("Could not hide zhuyin. Reload to try again.");
    });
    status("");
  };
  viewer.srcdoc = html;
  try { localStorage.setItem("lastArticle", id); } catch {}
}

$("uploadBtn").onclick = () => $("fileInput").click();
$("fileInput").onchange = guard(async e => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  if (file.size > 30 * 1024 * 1024) return status("File is over 30 MB.");
  status("Uploading...");
  const form = new FormData();
  form.append("file", file);
  const saved = await (await api("/api/articles", { method: "POST", body: form })).json();
  if (narrow.matches) setLibrary(false);
  await loadArticles();
  await openArticle(saved.id);
});

// The server adds zhuyin, which can take a while. Keep reading meanwhile.
async function addArticle(path, body) {
  status("Adding the article and its zhuyin. This can take a few minutes...");
  let saved;
  try {
    saved = await (await api(path, json("POST", body))).json();
  } catch (err) {
    // fetch itself fails with a TypeError when the connection drops
    throw err instanceof TypeError
      ? new Error("The connection was lost. The article may still arrive: reload in a few minutes.") : err;
  }
  await loadArticles();
  status(`Added "${saved.title}".`);
  if (!chosenId) await openArticle(saved.id);
}

$("linkForm").onsubmit = guard(async e => {
  e.preventDefault();
  const input = $("linkInput"), button = $("linkBtn");
  input.disabled = button.disabled = true;
  button.textContent = "Adding...";
  try {
    await addArticle("/api/articles/import", { url: input.value });
    input.value = "";
  } finally {
    input.disabled = button.disabled = false;
    button.textContent = "Add";
  }
});

// Photos are read by the server, and their text goes in the box for checking.
// They are kept with the article, as JPEGs in base64.
const MAX_PHOTOS = 20;
const MAX_PHOTOS_SIZE = 28e6;   // the server takes 30 MB in all
let photos = [];   // { data, saved }: saved is its position in the article being edited

// A smaller JPEG uploads faster and reads as well. It also leaves out the photo's location.
async function shrink(file) {
  let image;
  try { image = await createImageBitmap(file, { imageOrientation: "from-image" }); }
  catch { throw new Error(`"${file.name}" can't be opened as a photo. Try a JPEG or PNG.`); }
  const scale = Math.min(1, 2000 / Math.max(image.width, image.height));
  const canvas = el("canvas");
  canvas.width = Math.max(1, Math.round(image.width * scale));
  canvas.height = Math.max(1, Math.round(image.height * scale));
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#fff";   // behind transparent pictures
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.drawImage(image, 0, 0, canvas.width, canvas.height);
  image.close();
  return new Promise((done, fail) => canvas.toBlob(
    blob => blob ? done(blob) : fail(new Error("The photo could not be prepared.")), "image/jpeg", 0.85));
}
const toBase64 = blob => new Promise((done, fail) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result.split(",")[1]);
  reader.onerror = () => fail(new Error("The photo could not be prepared."));
  reader.readAsDataURL(blob);
});

// The box is for a new article, or for editing a saved one
let editing = null;   // { id, version, before, draft }: the text before, and what the box held for a new article
let reading = false;  // photos are being read
let saving = false;
const boxState = () => ({ title: $("pasteTitle").value, text: $("pasteText").value, photos });
const sameBox = (a, b) => a.title === b.title && a.text === b.text
  && a.photos.length === b.photos.length && a.photos.every((photo, i) => photo === b.photos[i]);
function fillBox({ title, text, photos: all }) {
  $("pasteTitle").value = title;
  $("pasteText").value = text;
  photos = [...all];
  renderBox();
}
function stopEditing() {
  const { draft } = editing;
  editing = null;
  fillBox(draft);
}

function renderBox() {
  $("pasteHeading").textContent = editing ? "Edit article" : photos.length ? "Check the text" : "Paste text";
  $("pasteSubmit").textContent = editing ? "Save" : "Add";
  for (const id of ["pasteBtn", "photoBtn", "morePhotosBtn", "pasteSubmit", "pasteCancel"]) $(id).disabled = reading || saving;
  document.querySelectorAll("#articleList .edit").forEach(button => button.disabled = reading || saving);
  $("photoList").hidden = !photos.length;
  $("photoList").replaceChildren(...photos.map((photo, i) => {
    const box = el("div"), view = el("button", "photo"), image = el("img"), remove = el("button", "remove", "×");
    view.type = remove.type = "button";
    image.src = `data:image/jpeg;base64,${photo.data}`;
    image.alt = `Photo ${i + 1}`;
    view.title = "Make larger or smaller";
    view.append(image);
    view.onclick = () => box.classList.toggle("large");
    remove.ariaLabel = remove.title = `Remove photo ${i + 1}`;
    remove.disabled = reading;
    remove.onclick = () => { photos.splice(i, 1); renderBox(); };
    box.append(view, remove);
    return box;
  }));
}

$("photoBtn").onclick = $("morePhotosBtn").onclick = () => $("photoInput").click();
$("photoInput").onchange = guard(async e => {
  const files = [...e.target.files], target = editing;
  e.target.value = "";
  if (!files.length || reading || saving) return;
  if (photos.length + files.length > MAX_PHOTOS) throw new Error(`An article can have up to ${MAX_PHOTOS} photos.`);
  reading = true;
  renderBox();
  let empty = 0, failure;
  try {
    for (const [i, file] of files.entries()) {
      status(`Reading photo ${i + 1} of ${files.length}...`);
      const small = await shrink(file), data = await toBase64(small), form = new FormData();
      if (photos.reduce((sum, photo) => sum + photo.data.length, data.length) > MAX_PHOTOS_SIZE)
        throw new Error("That is too many large photos for one article.");
      form.append("file", small, "photo.jpg");
      const { text } = await (await api("/api/photos/text", { method: "POST", body: form })).json();
      if (editing !== target) return status("");   // the box was closed meanwhile
      if (!text) { empty++; continue; }
      photos.push({ data });
      const box = $("pasteText");
      box.value += (box.value && "\n") + text;
      box.scrollTop = box.scrollHeight;
    }
  } catch (err) { failure = err; }   // what was read before it is still worth showing
  finally {
    reading = false;
    renderBox();
  }
  if (photos.length && empty < files.length && !$("pasteDialog").open) $("pasteDialog").showModal();
  if (failure) throw failure;
  status(empty ? `No text found in ${empty} of ${files.length} photos.` : "");
});

// The saved page holds the text and the photos: see app/pasted.py
async function editArticle(a) {
  status("Loading...");
  const res = await api(`/api/articles/${a.id}`);
  const doc = new DOMParser().parseFromString(await res.text(), "text/html");
  if (editing || reading || saving || $("pasteDialog").open) return;
  const before = {
    title: clean(doc.querySelector("h1").textContent),
    text: [...doc.querySelectorAll("p")].map(p => clean(p.textContent)).join("\n"),
    photos: [...doc.querySelectorAll("figure img")].map((image, saved) => ({ data: image.src.split(",")[1], saved })),
  };
  editing = { id: a.id, version: res.headers.get("X-Version"), before, draft: boxState() };
  fillBox(before);
  status("");
  $("pasteDialog").showModal();
}

$("pasteBtn").onclick = () => $("pasteDialog").showModal();
function cancelBox(e) {
  if (reading || editing && !sameBox(boxState(), editing.before) && !confirm("Discard your changes?"))
    return e.preventDefault();
  if (e.type !== "cancel") $("pasteDialog").close();   // Escape and the back button close it themselves
}
$("pasteCancel").onclick = $("pasteDialog").oncancel = cancelBox;
$("pasteDialog").onclose = () => { if (editing && !saving) stopEditing(); };
try { $("geminiBox").checked = localStorage.getItem("gemini") !== "no"; } catch {}
$("geminiBox").onchange = e => {
  try { localStorage.setItem("gemini", e.target.checked ? "yes" : "no"); } catch {}
};
$("pasteForm").onsubmit = guard(async () => {   // this also closes the dialog
  const { title, text } = boxState(), gemini = $("geminiBox").checked;
  saving = true;
  renderBox();
  $("pasteBtn").textContent = editing ? "Saving..." : "Adding...";
  try {   // after an error the text is still there, to try again
    if (editing) {
      await saveEdit({ title, text, gemini, version: editing.version, photos: photos.map(p => p.saved ?? p.data) });
      stopEditing();
    } else {
      await addArticle("/api/articles/text", { title, text, gemini, photos: photos.map(p => p.data) });
      fillBox({ title: "", text: "", photos: [] });
    }
  } catch (err) {
    if (editing) $("pasteDialog").showModal();
    throw err;
  } finally {
    saving = false;
    renderBox();
    $("pasteBtn").textContent = "Paste text";
  }
});

async function saveEdit(body) {
  const { id } = editing;
  status("Saving the article and its zhuyin. This can take a few minutes...");
  let saved;
  try {
    saved = await (await api(`/api/articles/${id}/text`, json("PUT", body))).json();
  } catch (err) {
    throw err instanceof TypeError
      ? new Error("The connection was lost. The changes may still be saved: try again in a few minutes.") : err;
  }
  // It is saved: a failure from here on must not bring the box back
  await guard(async () => {
    await loadNotes();   // highlights moved with their words
    await loadArticles();
    const { scrollX, scrollY } = viewer.contentWindow;
    if (chosenId === id) await openArticle(id, [scrollX, scrollY]);
    status(`Saved "${saved.title}".`);
  })();
}

async function deleteArticle(a) {
  if (!confirm(`Delete "${a.title}"? Highlights are kept.`)) return;
  await api(`/api/articles/${a.id}`, { method: "DELETE" });
  if (a.id === chosenId) await openArticle("");
  await loadArticles();
}

// ---------- appearance ----------
// Numbers stand upright in columns, unless they are part of a Latin word (COVID-19, 5G).
// CSS can't pick them out, so wrap them, in an element no article's own style can match.
const NUMBER = /(?<![\p{Script=Latin}\d]|\p{Script=Latin}-|\d[.,:])\d+(?:[.,:]\d+)*(?![\p{Script=Latin}\d]|[.,:]\d)%?/gu;
function wrapNumbers(doc) {
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode())
    if (!walker.currentNode.parentElement.closest("reader-number, script, style")) nodes.push(walker.currentNode);
  for (const node of nodes) {
    for (const match of [...node.data.matchAll(NUMBER)].reverse()) {   // last first, so positions stay right
      const number = node.splitText(match.index);
      number.splitText(match[0].length);
      const wrapper = doc.createElement("reader-number");
      number.replaceWith(wrapper);
      wrapper.append(number);
    }
  }
}

function styleArticle() {
  const doc = viewer.contentDocument;
  if (!doc?.body) return;
  if (vertical) wrapNumbers(doc);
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
    /* Without rounded widths, text stays in place when zhuyin is hidden */
    body { text-rendering:geometricPrecision; }
    p, li { text-align:start !important; }
    img { max-width:100% !important; height:auto; }
    ${vertical ? `
    html, body { writing-mode:vertical-rl !important; width:auto !important; height:auto !important;
      max-width:none !important; max-height:none !important; }
    body { line-height:2.2 !important; }   /* columns look closer together than lines */
    /* Zhuyin fonts swap in digits drawn sideways for vertical text: turn that off */
    reader-number { text-orientation:upright; font-feature-settings:"vert" 0; }
    html { overscroll-behavior:none; }   /* a swipe past the end is not "back" */
    body { padding:1em 1em 72px !important; }   /* the action bar fits below the columns */
    img { max-width:90vw !important; max-height:calc(100vh - 110px) !important; width:auto; }` : ""}
    mark.user-hl { background:${css.getPropertyValue("--hl")}; color:inherit; border-radius:3px; }
    ${touch ? `
    html { -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
    ::highlight(reader-selection) { background:${css.getPropertyValue("--accent")}; color:#fff; }` : ""}`;
}
$("sizeRange").oninput = styleArticle;

// Zhuyin can be hidden on common words. Each word is wrapped once, with the first slider
// position that hides it; after that the slider only changes the style. The font draws
// characters without zhuyin at the same width (ss10), so neither text nor layout changes.
const COMMON = [0, 500, 1000, 2000, 3000, 5000, 10000, Infinity];
const level = () => +$("zhuyinRange").value;
const hasZhuyin = doc => /[\u{E01E1}-\u{E01EF}]/u.test(doc.body.textContent) ||
  [...doc.querySelectorAll("body, p")].some(e => /bpmf|bopomofo|zhuyin/i.test(getComputedStyle(e).fontFamily));

function wrapWords() {
  for (const [block, { lengths, ranks }] of blockWords) {
    const steps = lengths.flatMap((length, i) =>   // one for each character
      Array(length).fill(ranks[i] ? COMMON.findIndex(n => ranks[i] <= n) : COMMON.length - 1));
    const pieces = [];   // neighbours with the same step go together
    unitsIn(block).forEach((unit, i) => {
      const step = /\p{Script=Han}/u.test(unit.char) && steps[i], last = pieces.at(-1);
      if (!step) return;
      if (last?.node === unit.node && last.step === step && last.end === unit.start) last.end = unit.end;
      else pieces.push({ ...unit, step });
    });
    for (const { node, start, end, step } of pieces.reverse()) {   // last first, so positions stay right
      const text = node.splitText(start);
      text.splitText(end - start);
      const wrapper = block.ownerDocument.createElement("reader-word");
      wrapper.dataset.step = step;
      text.replaceWith(wrapper);
      wrapper.append(text);
    }
  }
}

function showLevel() {
  const usable = !articleId || hasZhuyin(viewer.contentDocument), n = COMMON[level()];
  $("zhuyinRange").disabled = !usable;
  $("zhuyinRange").ariaValueText = $("zhuyinText").textContent =
    !usable ? "This article has no zhuyin" : !n ? "On every word" : n === Infinity ? "None"
      : `Excluding ${n.toLocaleString("en")} most common words`;
}

function setZhuyin() {
  showLevel();
  const doc = viewer.contentDocument;
  if (!articleId || !blockWords.size || $("zhuyinRange").disabled) return;
  let style = doc.getElementById("reader-zhuyin");
  if (!style) {
    if (!level()) return;
    wrapWords();
    style = doc.createElement("style");
    style.id = "reader-zhuyin";
    // An uploaded article's own font may not be able to hide every reading
    style.textContent = `
      @font-face { font-family:"Bpmf Reader Kai"; src:url("/fonts/BpmfReaderKai.woff2") format("woff2"); }
      ${COMMON.slice(1).map((_, i) => `html[data-zhuyin~="${i + 1}"] reader-word[data-step="${i + 1}"]`)} {
        font-family:"Bpmf Reader Kai", "Noto Sans TC", sans-serif; font-feature-settings:"ss10"; }`;
    doc.head.append(style);
  }
  doc.documentElement.dataset.zhuyin = COMMON.slice(1, level() + 1).map((_, i) => i + 1).join(" ");
}
$("zhuyinRange").oninput = () => {
  setZhuyin();
  try { localStorage.setItem("zhuyin", level()); } catch {}
};
try { $("zhuyinRange").value = localStorage.getItem("zhuyin") || 0; } catch {}

// Switching between lines and columns keeps your place: the paragraph at the reading
// edge (the top, or the right in columns) and how far into it you were
function setVertical(on) {
  const doc = viewer.contentDocument, win = viewer.contentWindow;
  const started = win.scrollX || win.scrollY;
  const edges = block => {   // distance from the reading edge to the block's start, and its length
    const r = block.getBoundingClientRect();
    return vertical ? [win.innerWidth - r.right, r.width] : [r.top, r.height];
  };
  const block = started && [...doc.querySelectorAll(BLOCKS)].find(b => {
    const [start, length] = edges(b);
    return length && start + length > 0;
  });
  const [start, length] = block ? edges(block) : [];
  const part = Math.max(0, -start / length);

  vertical = on;
  $("verticalBtn").ariaPressed = on;
  $("horizontalBtn").ariaPressed = !on;
  styleArticle();
  if (!block) return;
  const [newStart, newLength] = edges(block);
  const by = newStart + part * newLength;
  win.scrollBy(vertical ? { left: -by, behavior: "instant" } : { top: by, behavior: "instant" });
}
function chooseVertical(on) {
  if (on === vertical) return;
  setVertical(on);
  try { localStorage.setItem("vertical", on ? "1" : ""); } catch {}
}
$("verticalBtn").onclick = () => chooseVertical(true);
$("horizontalBtn").onclick = () => chooseVertical(false);

// Columns scroll sideways, so make the wheel and the paging keys do that
function bindScrolling(doc) {
  const win = doc.defaultView;
  const forward = (px, behavior) => win.scrollBy({ left: -px, behavior });
  doc.addEventListener("wheel", e => {
    if (!vertical || e.ctrlKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
    e.preventDefault();
    forward(e.deltaY * [1, 40, win.innerWidth][e.deltaMode], "instant");
  }, { passive: false });
  doc.addEventListener("keydown", e => {
    if (!vertical || e.ctrlKey || e.altKey || e.metaKey) return;
    const page = win.innerWidth * 0.9, all = doc.documentElement.scrollWidth;
    const px = { PageDown: page, PageUp: -page, " ": e.shiftKey ? -page : page, Home: -all, End: all }[e.key];
    if (!px) return;
    e.preventDefault();
    forward(px, "smooth");
  });
}
$("themeSelect").onchange = e => { document.body.dataset.theme = e.target.value; styleArticle(); };

// The left sidebar and the panel each have an arrow that stays at the edge when closed
function side(button, closedClass, name) {
  const set = open => {
    document.body.classList.toggle(closedClass, !open);
    button.ariaExpanded = open;
    button.ariaLabel = button.title = `${open ? "Close" : "Open"} ${name}`;
  };
  button.onclick = () => set(document.body.classList.contains(closedClass));
  return set;
}
const setPanel = side($("panelBtn"), "no-panel", "panel");
const setLibrary = side($("libraryBtn"), "no-library", "sidebar");
$("backdrop").onclick = () => setLibrary(false);   // only on narrow screens

function showPane(id) {
  const box = $(id).closest("aside");
  (box.id === "panel" ? setPanel : setLibrary)(true);
  box.querySelectorAll("[data-tab]").forEach(b =>
    b.classList.toggle("active", b.dataset.tab === id));
  box.querySelectorAll(".pane").forEach(p => p.hidden = p.id !== id);
}
document.querySelectorAll("[data-tab]").forEach(b => b.onclick = () => showPane(b.dataset.tab));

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
  selection = { text, context: block ? clean(block.textContent) : text, start, end, answers: {} };
  $("selectedPreview").textContent = text;
  $("aiOutput").textContent = "The answer will appear here.";
}

// ---------- touch selection ----------
// A long press normally starts the phone's own selection, whose toolbar and search
// panel cover ours. So on touch screens the article is not selectable and we do it
// here: tap for a word, hold and slide for a passage.
//
// The server splits the article into words, because Chrome on Android splits Chinese
// into single characters. Until its answer arrives the browser's splitter is used.
let blockWords = new Map();   // block -> { lengths, ranks } of its words; rank 1 is the most common, 0 is rare
const blockOf = node =>
  node.parentElement.closest(BLOCKS) || node.parentElement.closest(":not(mark.user-hl, reader-number, reader-word)");
function unitsIn(block) {
  const walker = block.ownerDocument.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  const all = [];
  while (walker.nextNode()) all.push(...units(walker.currentNode));
  return all;
}
async function loadWords(doc) {
  blockWords = new Map();
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
  const found = new Set();
  while (walker.nextNode())
    if (/\p{Script=Han}/u.test(walker.currentNode.data)) found.add(blockOf(walker.currentNode));
  const blocks = [...found];
  const texts = blocks.map(b => unitsIn(b).map(u => u.char).join(""));
  const { lengths, ranks } = await (await api("/api/words", json("POST", { texts }))).json();
  if (doc === viewer.contentDocument)
    blockWords = new Map(blocks.map((b, i) => [b, { lengths: lengths[i], ranks: ranks[i] }]));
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
  const [slackX, slackY] = vertical ? [8, 0] : [0, 8];   // the gap between lines counts too
  const hit = options.find(u => [...rangeOver(doc, u, u).getClientRects()].some(r =>
    x >= r.left - slackX && x <= r.right + slackX && y >= r.top - slackY && y <= r.bottom + slackY));
  return hit || (near ? options[0] : null);
}

// The word around a character, or null for punctuation and spaces
function wordAround(doc, unit) {
  if (!/[\p{L}\p{N}]/u.test(unit.char)) return null;
  const block = blockOf(unit.node);
  const all = unitsIn(block);
  const index = all.findIndex(u => u.node === unit.node && u.start === unit.start);
  const lengths = blockWords.get(block)?.lengths || (segmenter
    ? [...segmenter.segment(all.map(u => u.char).join(""))].map(s => [...s.segment].length)
    : all.map(() => 1));
  let pos = 0;
  for (const length of lengths) {
    if (index < pos + length) return rangeOver(doc, all[pos], all[pos + length - 1]);
    pos += length;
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
const LABELS = { define: "Define", english: "Explain 英", explain: "Explain 中" };

// Everything looked up for a selection, as saved with its highlight
const lookups = ({ answers }) => clip(Object.entries(answers)
  .map(([action, answer]) => `[${LABELS[action]}]\n${answer.trim()}`).join("\n\n"), 20000);

// Define starts each source's part with a line naming it
function showAnswer(out, action, answer) {
  if (action !== "define") { out.textContent = answer; return; }
  out.replaceChildren(...answer.split(/^(Source: .*)$/m).map((part, i) => i % 2 ? el("strong", "source", part) : part));
}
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
      showAnswer(out, action, answer);
      if (done) break;
    }
    target.answers[action] = answer;
    const note = notes.find(n => n.id === target.noteId);
    if (note) await putNote({ ...note, aiNote: lookups(target) });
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
    aiNote: lookups(target),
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
  // An answer may have finished while that was saving
  if (lookups(target) !== note.aiNote && notes.includes(note))
    await putNote({ ...note, aiNote: lookups(target) });
});

async function loadNotes() {
  notes = await (await api("/api/notes")).json();
  notes.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  renderNotes();
}

function renderNotes() {
  $("noteCount").textContent = notes.length;
  $("exportBtn").disabled = !notes.length;
  $("noteList").replaceChildren(...notes.map(n => {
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
  if (narrow.matches) setPanel(false);
  if (innerWidth < 1100) setLibrary(false);   // leave room to read
  await loadNotes();
  let last = "";
  try { setVertical(!!localStorage.getItem("vertical")); } catch {}
  try { last = localStorage.getItem("lastArticle") || ""; } catch {}
  await loadArticles();
  if (!articles.length) showPane("articlesPane");
  await openArticle(last);
})();
