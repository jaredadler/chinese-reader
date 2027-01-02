"""The whole reading flow in a real browser, on desktop and phone-sized screens."""
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "article.html"
VS = "\U000e01e0"
expect.set_options(timeout=15_000)


@pytest.fixture(scope="session")
def word_list():
    """Builds the word list once, as the Dockerfile does, or every server would."""
    subprocess.run([sys.executable, "-m", "app.words"], cwd=ROOT, check=True)


@pytest.fixture
def server(tmp_path, word_list):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "STORAGE": "local", "FAKE_AI": "1", "DATA_DIR": str(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        yield url
    finally:
        proc.terminate()
        proc.wait(10)


SCREENS = {
    "desktop": {"viewport": {"width": 1280, "height": 800}},
    "phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True},
}


@pytest.fixture(params=SCREENS)
def page(request, browser, server):
    context = browser.new_context(
        **SCREENS[request.param], base_url=server, permissions=["clipboard-read", "clipboard-write"])
    page = context.new_page()
    page.is_phone = request.param == "phone"
    page.press_button = lambda loc: loc.tap() if request.param == "phone" else loc.click()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.problems = problems
    page.goto("/")
    yield page
    context.close()


def select(page, selector, start, end):
    """Select characters of an element's text, as a mouse drag would."""
    page.evaluate("""([selector, start, end, phone]) => {
        const doc = document.getElementById("viewer").contentDocument;
        const walker = doc.createTreeWalker(doc.querySelector(selector), NodeFilter.SHOW_TEXT);
        const range = doc.createRange();
        let pos = 0, node;
        while ((node = walker.nextNode())) {
          if (start >= pos && start <= pos + node.length) range.setStart(node, start - pos);
          if (end >= pos && end <= pos + node.length) { range.setEnd(node, end - pos); break; }
          pos += node.length;
        }
        if (phone) return choose(doc, range, clean(range.toString()));
        const sel = doc.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
    }""", [selector, start, end, page.is_phone])


def point(page, selector, index):
    """Where a character of an element's text is on the screen."""
    return page.evaluate("""([selector, index]) => {
        const viewer = document.getElementById("viewer"), doc = viewer.contentDocument;
        const walker = doc.createTreeWalker(doc.querySelector(selector), NodeFilter.SHOW_TEXT);
        let pos = 0, node;
        while ((node = walker.nextNode()) && index >= pos + node.length) pos += node.length;
        const range = doc.createRange();
        range.setStart(node, index - pos);
        range.setEnd(node, index - pos + 1);
        const box = range.getBoundingClientRect(), frame = viewer.getBoundingClientRect();
        return [frame.x + box.x + box.width / 2, frame.y + box.y + box.height / 2];
    }""", [selector, index])


def finger(page, *points, hold):
    """Press at the first point, wait `hold` ms, move through the others and let go."""
    cdp = page.context.new_cdp_session(page)
    for i, (x, y) in enumerate(points):
        cdp.send("Input.dispatchTouchEvent", {
            "type": "touchMove" if i else "touchStart", "touchPoints": [{"x": x, "y": y}]})
        if not i:
            page.wait_for_timeout(hold)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def select_bank(page):
    """Select 銀行 in the first paragraph the way a reader would."""
    if page.is_phone:
        page.touchscreen.tap(*point(page, "#first", 3))
    else:
        select(page, "#first", 2, 4)


def deselect(page):
    if page.is_phone:
        frame = page.locator("#viewer").bounding_box()
        page.touchscreen.tap(frame["x"] + 5, frame["y"] + 5)
    else:
        page.evaluate("document.getElementById('viewer').contentDocument.getSelection().removeAllRanges()")
    expect(page.locator("#actionBar")).to_be_hidden()


def upload(page, path=FIXTURE):
    page.locator("#fileInput").set_input_files(path)
    article = page.frame_locator("#viewer")
    expect(article.locator("#reader-style")).to_be_attached()
    return article


def test_reading_flow(page):
    page.on("dialog", lambda d: d.accept())
    article = upload(page)
    expect(page.locator("#articleList [aria-current]")).to_contain_text("銀行的長假")
    expect(article.locator("#first")).to_contain_text(f"銀行{VS}")

    bar = page.locator("#actionBar")
    select_bank(page)
    expect(bar).to_be_visible()
    box, width = bar.bounding_box(), page.viewport_size["width"]
    assert box["x"] >= 0 and box["x"] + box["width"] <= width  # fits the screen
    with page.expect_request("**/api/explain") as sent:
        page.press_button(page.get_by_role("button", name="Look up in Dictionary"))
    body = sent.value.post_data_json
    assert body["text"] == "銀行"
    assert body["context"].startswith("他在銀行工作了十年")
    assert VS not in body["text"] + body["context"]
    expect(page.locator("#aiOutput")).to_contain_text("ㄧㄣˊ ㄏㄤˊ\n1. bank")
    expect(page.locator("#aiOutput .source")).to_have_text("Source: CC-CEDICT (CC BY-SA 4.0)")

    # A later answer replaces the dictionary entry
    deselect(page)
    select_bank(page)
    page.press_button(page.get_by_role("button", name="Explain in Chinese"))
    expect(page.locator("#aiOutput")).to_contain_text("This is a test reply.")

    # Highlight the same words; both lookups are saved with them
    deselect(page)
    select_bank(page)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    mark = article.locator("mark.user-hl")
    expect(mark).to_have_text(f"銀行{VS}")  # the code stays with its character
    note = page.locator("#notesPane .box")
    saved = re.compile(r"\[Define\]\nSource: CC-CEDICT[^\n]*\nㄧㄣˊ ㄏㄤˊ\n1\. bank.*\[Explain 中\]\n.*test reply\.", re.S)
    expect(note).to_contain_text(saved)

    # So is one made after highlighting
    select_bank(page)
    with page.expect_request("**/api/explain") as sent:
        page.press_button(page.get_by_role("button", name="Explain in English"))
    assert sent.value.post_data_json["action"] == "english"
    expect(note).to_contain_text("[Explain 英]\n")
    expect(note).to_contain_text(saved)

    page.reload()
    expect(mark).to_have_text(f"銀行{VS}")
    expect(page.locator("#noteCount")).to_have_text("1")

    page.press_button(page.locator("[data-tab=notesPane]"))
    with page.expect_download() as download:
        page.press_button(page.get_by_role("button", name="Export notes"))
    exported = Path(download.value.path()).read_text("utf-8")
    assert "## 銀行\n- Source: 銀行的長假" in exported and saved.search(exported)
    assert "[Explain 英]\n" in exported
    assert VS not in exported

    page.press_button(page.locator("#notesPane").get_by_role("button", name="Delete"))
    expect(page.get_by_role("button", name="Export notes")).to_be_disabled()
    expect(page.locator("#noteCount")).to_have_text("0")
    expect(mark).to_have_count(0)

    if page.is_phone:
        page.press_button(page.get_by_role("button", name="Open sidebar"))
    page.press_button(page.get_by_role("button", name='Delete "銀行的長假"'))
    expect(page.locator("#articleList")).to_contain_text("No articles yet")
    expect(article.locator("#first")).to_have_count(0)
    assert page.problems == []


def test_long_highlight_across_paragraphs(page, tmp_path):
    long = tmp_path / "long.html"
    long.write_text(f"<h1>長文</h1><p id=a>{'文' * 3000}</p><p id=b>{'字' * 3000}</p>", "utf-8")
    article = upload(page, long)
    select(page, "body", 2, 6002)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(article.locator("mark.user-hl")).to_have_count(2)
    page.reload()
    expect(article.locator("mark.user-hl")).to_have_count(2)
    assert page.problems == []


def test_article_scripts_never_run(page, tmp_path):
    bad = tmp_path / "bad.html"
    bad.write_text(
        "<h1>x</h1><script>parent.hacked = 1</script>"
        "<img src='data:,' onerror='parent.hacked = 1'><p id=p>text", "utf-8")
    upload(page, bad)
    page.wait_for_timeout(300)
    assert page.evaluate("window.hacked") is None


@pytest.mark.parametrize("page", ["phone"], indirect=True)
def test_touch_selection(page):
    article = upload(page)
    preview, bar = page.locator("#selectedPreview"), page.locator("#actionBar")

    # A swipe scrolls; it never selects
    x, y = point(page, "#first", 3)
    finger(page, (x, y), (x, y - 40), (x, y - 120), hold=20)
    page.wait_for_timeout(500)
    expect(bar).to_be_hidden()

    # Punctuation is not a word
    page.touchscreen.tap(*point(page, "#first", 13))
    expect(bar).to_be_hidden()

    # Hold and slide, forwards across paragraphs and then backwards
    finger(page, point(page, "#first", 3), point(page, "#second", 1), point(page, "#second", 3), hold=500)
    expect(bar).to_be_visible()
    expect(preview).to_have_text(re.compile("^銀行工作了十年，.*朋友都說$", re.S))
    finger(page, point(page, "#second", 3), point(page, "#second", 0), hold=500)
    expect(preview).to_have_text("朋友都說")

    page.press_button(page.get_by_role("button", name="Copy"))
    expect(page.locator("#status")).to_have_text("Copied.")
    assert page.evaluate("navigator.clipboard.readText()") == "朋友都說"

    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(article.locator("mark.user-hl")).to_have_text("朋友都說")
    # Still works on text that is now inside a highlight
    page.touchscreen.tap(*point(page, "#second", 0))
    expect(preview).to_have_text("朋友")

    # The phone's own selection, and so its toolbar, never started
    assert page.evaluate("document.getElementById('viewer').contentDocument.getSelection().toString()") == ""
    assert page.problems == []


@pytest.mark.parametrize("page", ["desktop"], indirect=True)
def test_no_copy_button_on_desktop(page):
    upload(page)
    select_bank(page)
    expect(page.locator("#actionBar")).to_be_visible()
    expect(page.locator("#copyBtn")).to_be_hidden()


@pytest.mark.parametrize("page", ["phone"], indirect=True)
def test_tap_selects_whole_words(page, tmp_path):
    # Chrome on Android splits Chinese into single characters
    page.add_init_script("""Intl.Segmenter = class {
        segment(text) { return [...text].map(segment => ({ segment })); }
    }""")
    page.reload()
    text = f"台灣的半導{VS}體產業，<b>畫蛇</b>添足。研究生命的起源𠮷了"
    plain = re.sub(f"<.*?>|{VS}", "", text)
    html = tmp_path / "words.html"
    html.write_text(f"<h1>詞</h1><p id=p>{text}</p><div id=d>他在銀行工作</div>", "utf-8")
    with page.expect_response("**/api/words") as reply:
        upload(page, html)
    assert reply.value.ok
    while not page.evaluate("blockWords.size"):
        page.wait_for_timeout(50)
    preview = page.locator("#selectedPreview")
    for word in ("台灣", "半導體", "產業", "畫蛇添足", "研究", "生命", "的"):
        start = plain.rindex(word) if word == "的" else plain.index(word)
        for i in range(start, start + len(word)):
            at = i + (2 if i > plain.index("導") else 0)  # the code is two UTF-16 units
            page.touchscreen.tap(*point(page, "#p", at))
            expect(preview).to_have_text(word)

    # Also outside a paragraph, and inside a highlight
    for _ in range(2):
        page.touchscreen.tap(*point(page, "#d", 3))
        expect(preview).to_have_text("銀行")
        if page.locator("#noteCount").inner_text() == "0":
            page.press_button(page.get_by_role("button", name="Highlight", exact=True))
            expect(page.locator("#noteCount")).to_have_text("1")
            deselect(page)
            page.evaluate("selection = null; document.getElementById('selectedPreview').textContent = ''")
    assert page.problems == []


def assert_fits(page):
    """One pixel too many gives the whole page scrollbars."""
    assert page.evaluate("""() => {
        const { scrollWidth, scrollHeight } = document.documentElement;
        return [scrollWidth, scrollHeight];
    }""") == [page.viewport_size["width"], page.viewport_size["height"]]


def test_panel_toggle(page):
    upload(page)
    answer, notes = page.locator("#aiPane"), page.locator("#notesPane")
    opener = page.get_by_role("button", name="Open panel")
    closer = page.get_by_role("button", name="Close panel")
    if page.is_phone:  # starts closed, with its tabs at the bottom edge
        expect(answer).to_be_hidden()
        row = page.locator("#panel .tabs").bounding_box()
        assert round(row["y"] + row["height"]) == page.viewport_size["height"]
        # The action bar stays clear of them
        select_bank(page)
        bar = page.locator("#actionBar").bounding_box()
        assert bar["y"] + bar["height"] <= row["y"]
        deselect(page)
        # A tab opens the panel on that tab
        page.press_button(page.locator("[data-tab=notesPane]"))
        expect(notes).to_be_visible()
        page.press_button(page.locator("[data-tab=aiPane]"))
    expect(answer).to_be_visible()
    assert_fits(page)
    width = page.locator("#viewer").bounding_box()["width"]
    page.press_button(closer)
    expect(answer).to_be_hidden()
    assert_fits(page)
    if not page.is_phone:  # the article gets the space
        assert page.locator("#viewer").bounding_box()["width"] > width + 300
    page.press_button(opener)
    expect(answer).to_be_visible()

    # An answer opens it too
    page.press_button(closer)
    select_bank(page)
    page.press_button(page.get_by_role("button", name="Look up in Dictionary"))
    expect(answer).to_contain_text("bank")
    assert page.problems == []


def test_library(page, tmp_path):
    page.on("dialog", lambda d: d.accept())
    items, current = page.locator("#articleList li"), page.locator("#articleList [aria-current]")
    opener = page.get_by_role("button", name="Open sidebar")
    closer = page.get_by_role("button", name="Close sidebar")
    expect(items).to_have_text("No articles yet. Upload an .html file, add a Wikipedia link, paste text or read a photo.")  # open when empty
    with page.expect_file_chooser():
        page.press_button(page.get_by_role("button", name="Upload article"))

    article = upload(page)
    other = tmp_path / "other.html"
    other.write_text(f"<h1>{'很長的標題' * 20}</h1><p id=other>另一篇", "utf-8")
    page.locator("#fileInput").set_input_files(other)
    expect(article.locator("#other")).to_be_visible()
    expect(items).to_have_count(2)
    expect(current).to_contain_text("很長的標題")
    assert_fits(page)

    if page.is_phone:  # drops down over the article, and closes once one is chosen
        expect(items.first).to_be_hidden()
        title = page.locator("#currentTitle")
        expect(title).to_contain_text("很長的標題")
        height = page.locator("#viewer").bounding_box()["height"]
        page.press_button(opener)
        assert page.locator("#viewer").bounding_box()["height"] == height
        expect(title).to_be_hidden()
        page.touchscreen.tap(200, page.viewport_size["height"] - 100)  # outside
        expect(items.first).to_be_hidden()
        page.press_button(title)  # the title opens the list too
    page.press_button(items.nth(1).locator(".title"))
    expect(article.locator("#first")).to_be_visible()
    expect(current).to_contain_text("銀行的長假")
    if page.is_phone:
        expect(items.first).to_be_hidden()
        page.press_button(opener)

    # Deleting another article leaves this one open
    page.press_button(items.first.locator(".trash"))
    expect(items).to_have_count(1)
    expect(article.locator("#first")).to_be_visible()

    # The other tab has the view options, and leaves the panel's tabs alone
    page.press_button(page.locator("[data-tab=viewPane]"))
    expect(items.first).to_be_hidden()
    expect(page.locator("#aiPane")).to_be_visible(visible=not page.is_phone)
    page.get_by_label("Color").select_option("dark")
    page.get_by_label("Size").fill("30")
    look = article.locator("body").evaluate("b => [getComputedStyle(b).backgroundColor, getComputedStyle(b).fontSize]")
    assert look == ["rgb(21, 22, 24)", "40px"]
    page.press_button(page.locator("[data-tab=articlesPane]"))
    expect(items.first).to_be_visible()

    page.press_button(closer)
    expect(items.first).to_be_hidden()
    assert_fits(page)
    page.press_button(opener)
    expect(items.first).to_be_visible()

    # Messages go away by themselves
    page.evaluate("status('Something went wrong.')")
    expect(page.locator("#status")).to_be_visible()
    expect(page.locator("#status")).to_have_text("", timeout=8000)
    assert page.problems == []


def test_vertical_text(page, tmp_path):
    long = tmp_path / "long.html"
    # Name a font: WenQuanYi, which Playwright installs, piles vertical text up in one spot
    style = "<style>body { font-family:'Noto Sans CJK TC' }</style>"
    long.write_text(style + "<h1>長文</h1>" + "".join(
        f"<p id=p{i}>{'他在銀行工作了十年，終於決定休一個長假。' * 8}</p>" for i in range(40)), "utf-8")
    article = upload(page, long)
    button, other = page.locator("#verticalBtn"), page.locator("#horizontalBtn")
    view = page.locator("#viewer")

    def switch():
        page.press_button(page.locator("[data-tab=viewPane]"))
        on, off = (other, button) if button.get_attribute("aria-pressed") == "true" else (button, other)
        for _ in range(2):  # the second press changes nothing
            page.press_button(on)
            expect(on).to_have_attribute("aria-pressed", "true")
            expect(off).to_have_attribute("aria-pressed", "false")
        if page.is_phone:
            page.press_button(page.get_by_role("button", name="Close sidebar"))

    def state():
        return page.evaluate("""() => {
            const w = document.getElementById("viewer").contentWindow, e = w.document.documentElement;
            return { x: w.scrollX, y: w.scrollY, wide: e.scrollWidth > w.innerWidth, tall: e.scrollHeight > w.innerHeight };
        }""")

    def offset(selector):
        """How far the start of a paragraph is past the reading edge, in paragraph lengths."""
        return page.evaluate("""selector => {
            const w = document.getElementById("viewer").contentWindow;
            const r = w.document.querySelector(selector).getBoundingClientRect();
            return vertical ? (r.right - w.innerWidth) / r.width : -r.top / r.height;
        }""", selector)

    assert state() == {"x": 0, "y": 0, "wide": False, "tall": True}
    switch()
    expect(button).to_have_attribute("aria-pressed", "true")
    assert state() == {"x": 0, "y": 0, "wide": True, "tall": False}  # starts at the right
    assert_fits(page)
    first = [point(page, "#p0", i) for i in (0, 1)]
    assert abs(first[0][0] - first[1][0]) < 2 and first[1][1] > first[0][1]  # downwards

    # Selecting and highlighting work in columns, and the action bar covers no text
    if page.is_phone:
        page.wait_for_timeout(300)
        page.touchscreen.tap(*point(page, "#p0", 3))
        expect(page.locator("#selectedPreview")).to_have_text(re.compile("^銀行?$"))
        finger(page, point(page, "#p0", 2), point(page, "#p0", 5), hold=500)
    else:
        select(page, "#p0", 2, 6)
    expect(page.locator("#selectedPreview")).to_have_text("銀行工作")
    bar = page.locator("#actionBar").bounding_box()
    lowest = max(point(page, "#p0", i)[1] for i in range(60))
    assert lowest + 12 < bar["y"]
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(article.locator("mark.user-hl")).to_have_text("銀行工作")

    # Scrolling forward moves left
    box = view.bounding_box()
    middle = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if page.is_phone:
        finger(page, middle, (middle[0] + 60, middle[1]), (middle[0] + 150, middle[1]), hold=20)
    else:
        page.mouse.move(*middle)
        page.mouse.wheel(0, 300)
    page.wait_for_timeout(300)
    assert state()["x"] < -50
    for _ in range(50):  # a swipe coasts, and a tap meanwhile would only stop it
        before = state()["x"]
        page.wait_for_timeout(150)
        if state()["x"] == before:
            break

    # Switching keeps your place, both ways
    page.evaluate("""() => {
        const w = document.getElementById("viewer").contentWindow;
        const r = w.document.querySelector("#p20").getBoundingClientRect();
        w.scrollBy(r.right - r.width / 2 - w.innerWidth, 0);
    }""")
    assert abs(offset("#p20") - 0.5) < 0.05
    switch()
    expect(button).to_have_attribute("aria-pressed", "false")
    assert state()["y"] > 0 and not state()["wide"]
    assert abs(offset("#p20") - 0.5) < 0.05
    switch()
    expect(button).to_have_attribute("aria-pressed", "true")
    assert abs(offset("#p20") - 0.5) < 0.05

    page.reload()  # remembered
    expect(article.locator("#p0")).to_be_visible()
    expect(button).to_have_attribute("aria-pressed", "true")
    assert state()["wide"]
    assert page.problems == []


def test_numbers_in_vertical_text(page, tmp_path):
    text = "2027年1月15日，3.5%的人和1,000位iPhone 16用戶在COVID-19時用5G看A4，1.5km。"
    numbers = ["2027", "1", "15", "3.5%", "1,000", "16"]
    html = tmp_path / "numbers.html"
    html.write_text(
        "<style>body { font-family:'Noto Sans CJK TC' } p > * { color:red }</style>"
        f"<h1>數字</h1><p id=p>{text}</p><div id=d>他有100元</div>", "utf-8")
    upload(page, html)

    def texts(selector):  # Playwright's own queries make the sandboxed article log warnings here
        return page.evaluate("""s => [...viewer.contentDocument.querySelectorAll(s)].map(e => e.textContent)""", selector)

    def loaded():
        for _ in range(100):  # the server's words arrive last
            if page.evaluate("articleId && (!touch || blockWords.size)"):
                return
            page.wait_for_timeout(200)

    assert texts("reader-number") == []

    # A highlight over part of a number is there before and after
    select(page, "#p", 2, 6)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(page.locator("#noteCount")).to_have_text("1")
    assert texts("mark.user-hl") == ["27年1"]
    page.evaluate("setVertical(true)")
    page.evaluate("setVertical(false)")
    page.evaluate("setVertical(true)")  # wrapping again changes nothing
    assert texts("#p") == [text]
    assert "".join(texts("mark.user-hl")) == "27年1"
    page.evaluate("try { localStorage.setItem('vertical', '1') } catch {}")
    page.reload()
    loaded()
    assert texts("#p reader-number") == numbers
    assert "".join(texts("mark.user-hl")) == "27年1"
    assert texts("#p") == [text]

    # Upright digits stack: each is a full character tall. Sideways ones are narrower.
    def height(char):
        return page.evaluate("""i => {
            const doc = document.getElementById("viewer").contentDocument;
            const walker = doc.createTreeWalker(doc.querySelector("#p"), NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode()) && i >= node.length) i -= node.length;
            const range = doc.createRange();
            range.setStart(node, i);
            range.setEnd(node, i + 1);
            return range.getBoundingClientRect().height;
        }""", text.index(char))
    assert height("2") > 1.3 * height("G")
    if page.is_phone:  # the words around a number can still be tapped
        page.evaluate("viewer.contentDocument.getElementById('d').scrollIntoView({ inline: 'nearest' })")
        x, y = point(page, "#d", 3)
        assert 0 < x < page.viewport_size["width"]
        page.touchscreen.tap(x, y)
        expect(page.locator("#selectedPreview")).to_have_text("100")
    assert page.problems == []


def test_add_from_link(page):
    page.route("**/api/articles/import", lambda route: route.fulfill(
        json=page.request.post("/api/articles", headers={"X-Requested-With": "x"}, multipart={
            "file": {"name": "a.html", "mimeType": "text/html", "buffer": FIXTURE.read_bytes()}}).json()))
    article, box = page.frame_locator("#viewer"), page.get_by_label("Wikipedia link")
    add = page.get_by_role("button", name="Add", exact=True)
    box.fill("https://zh.wikipedia.org/wiki/a")
    page.press_button(add)
    expect(page.locator("#articleList li")).to_have_count(1)
    expect(article.locator("#first")).to_be_visible()  # opened, as nothing else was
    expect(box).to_have_value("")
    expect(add).to_be_enabled()
    assert_fits(page)
    assert page.problems == []

    # Refused by the server; the link stays, to be corrected
    page.unroute("**/api/articles/import")
    if page.is_phone and not box.is_visible():
        page.press_button(page.get_by_role("button", name="Open sidebar"))
    box.fill("https://example.com/wiki/a")
    page.press_button(add)
    expect(page.locator("#status")).to_contain_text("Only Chinese Wikipedia articles")
    expect(box).to_have_value("https://example.com/wiki/a")
    expect(page.locator("#articleList li")).to_have_count(1)


def test_zhuyin_font(page, tmp_path):
    html = tmp_path / "zhuyin.html"
    html.write_text(
        "<style>@font-face { font-family:Z; src:url(/fonts/BpmfReaderKai.woff2) } body { font-family:Z }</style>"
        "<h1>字</h1><p id=p>1887年NATO</p>", "utf-8")
    upload(page, html)
    page.evaluate("setVertical(true)")
    page.evaluate("viewer.contentDocument.fonts.ready.then(() => 0)")
    assert page.evaluate("[...viewer.contentDocument.fonts].map(f => f.status)") == ["loaded"]
    size = page.evaluate("parseFloat(getComputedStyle(viewer.contentDocument.body).fontSize)")
    # Upright digits are a full character apart; this font's sideways ones are about half
    assert point(page, "#p", 1)[1] - point(page, "#p", 0)[1] > 0.9 * size
    assert point(page, "#p", 6)[1] - point(page, "#p", 5)[1] < 0.9 * size
    assert page.problems == []


def test_zhuyin_level(page, tmp_path):
    html = tmp_path / "level.html"
    html.write_text(
        "<style>@font-face { font-family:BpmfX; src:url(/fonts/BpmfReaderKai.woff2) } body { font-family:BpmfX }</style>"
        "<h1>字</h1><p id=p>他的校長\U000e01e1在<b>銀</b>行\U000e01e1工作，2027年畫蛇添足。</p>"
        + "<p>他的校長在銀行工作，畫蛇添足。</p>" * 30, "utf-8")
    upload(page, html)

    def ready():
        for _ in range(100):
            if page.evaluate("articleId && blockWords.size"):
                return
            page.wait_for_timeout(200)
        raise AssertionError("no words")

    def hidden():
        return page.evaluate("""[...viewer.contentDocument.querySelectorAll("#p reader-word")]
            .filter(e => getComputedStyle(e).fontFeatureSettings.includes("ss10"))
            .map(e => clean(e.textContent)).join("")""")

    def text():
        return page.evaluate("viewer.contentDocument.body.textContent")

    def slide(to):
        page.evaluate("n => { $('zhuyinRange').value = n; $('zhuyinRange').oninput(); }", to)

    ready()
    height = "viewer.contentDocument.documentElement.scrollHeight"
    page.evaluate("viewer.contentDocument.fonts.ready.then(() => 0)")
    before, place, tall = text(), point(page, "#p", 3), page.evaluate(height)
    select(page, "#p", 2, 7)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(page.locator("#noteCount")).to_have_text("1")
    assert hidden() == ""

    found = []
    for n in range(8):
        slide(n)
        found.append(hidden())
        assert text() == before
    assert "他的" in found[1] and "銀行" not in found[2] and "銀行" in found[3]
    assert "畫蛇添足" not in found[6] and found[7] == "他的校長在銀行工作年畫蛇添足"
    assert all(set(a) <= set(b) for a, b in zip(found, found[1:]))
    page.evaluate("viewer.contentDocument.fonts.ready.then(() => 0)")
    # Nothing moves, but for rounding
    assert point(page, "#p", 3) == pytest.approx(place, abs=1) and page.evaluate(height) == tall
    slide(0)
    assert hidden() == ""

    # Remembered, and the highlight is still in its place
    slide(3)
    page.reload()
    ready()
    page.wait_for_timeout(300)
    assert hidden() == found[3]
    marked = page.evaluate("""[...viewer.contentDocument.querySelectorAll("mark.user-hl")]
        .map(e => e.textContent).join("")""")
    assert marked and marked == page.evaluate(
        "([a, b]) => viewer.contentDocument.querySelector('#p').textContent.slice(a, b)", [2, 7])
    page.evaluate("showPane('viewPane')")
    expect(page.locator("#zhuyinText")).to_have_text("Excluding 2,000 most common words")
    assert_fits(page)
    assert page.problems == []


def test_zhuyin_level_without_zhuyin(page, tmp_path):
    html = tmp_path / "plain.html"
    html.write_text("<h1>字</h1><p>他在銀行工作</p>", "utf-8")
    upload(page, html)
    expect(page.locator("#zhuyinRange")).to_be_disabled()
    expect(page.locator("#zhuyinText")).to_have_text("This article has no zhuyin")


def test_reading_level(page, tmp_path):
    html = tmp_path / "easy.html"
    html.write_text("<h1>家</h1><p>我的爸爸媽媽在家吃飯，弟弟喝茶。你是學生，他是老師。</p>", "utf-8")
    upload(page, html)
    badges = page.locator("#articleList .level")
    expect(badges).to_have_count(2)
    shown = badges.all_text_contents()
    assert re.fullmatch("TOCFL (Novice|A1)", shown[0]) and re.fullmatch("HSK [12]", shown[1])

    page.evaluate("showPane('viewPane')")
    expect(page.locator("#levelText")).to_have_text(", ".join(shown))
    page.press_button(page.locator("#levelDetails summary"))
    expect(page.locator("#levelTable tr")).to_have_count(8)
    expect(page.locator("#levelTable tr").last).to_have_text("C2100%7–9100%")
    assert page.locator("#levelTable th.reached").all_text_contents() == [s.split()[1] for s in shown]
    assert_fits(page)

    # An article saved before there were levels gets its own
    old = page.request.get("/api/articles").json()
    del old[0]["levels"]
    page.route("**/api/articles", lambda route: route.fulfill(json=old))
    with page.expect_response("**/details") as reply:
        page.reload()
    assert reply.value.ok
    expect(badges).to_have_text(shown)

    # Too little Chinese to tell
    page.unroute("**/api/articles")
    html.write_text("<h1>Hi</h1><p id=hi>你好</p>", "utf-8")
    page.locator("#fileInput").set_input_files(html)
    expect(page.locator("#articleList li")).to_have_count(2)
    expect(badges).to_have_count(2)
    expect(page.locator("#levelDetails")).to_be_hidden()
    assert page.problems == []


def test_paste_text(page):
    opener, dialog = page.get_by_role("button", name="Paste text", exact=True), page.locator("#pasteDialog")
    text, add = dialog.get_by_label("Text", exact=True), dialog.get_by_role("button", name="Add", exact=True)
    page.press_button(opener)
    page.press_button(add)  # nothing to add yet
    expect(dialog).to_be_visible()
    page.press_button(dialog.get_by_role("button", name="Cancel"))
    expect(dialog).to_be_hidden()

    page.press_button(opener)
    text.fill("銀行的長假\n他在銀行工作了十年。\n朋友都說很好。")
    page.press_button(dialog.get_by_label("Use Gemini"))
    assert_fits(page)
    with page.expect_request("**/api/articles/text") as sent:
        page.press_button(add)
    assert sent.value.post_data_json["gemini"] is False
    expect(dialog).to_be_hidden()
    expect(page.frame_locator("#viewer").locator("p")).to_have_count(2)
    expect(page.locator("#articleList .title")).to_contain_text("銀行的長假")
    expect(opener).to_be_enabled()
    expect(text).to_have_value("")

    # The choice is remembered, and text that couldn't be added isn't lost
    page.reload()
    page.route("**/api/articles/text", lambda route: route.fulfill(status=500, json={"detail": "Broken"}))
    if not opener.is_visible():
        page.press_button(page.get_by_role("button", name="Open sidebar"))
    page.press_button(opener)
    expect(dialog.get_by_label("Use Gemini")).not_to_be_checked()
    text.fill("再一篇")
    page.press_button(add)
    expect(page.locator("#status")).to_have_text("Broken")
    page.press_button(opener)
    expect(text).to_have_value("再一篇")


def test_photo(page, tmp_path):
    photo = tmp_path / "photo.png"
    page.screenshot(path=photo)
    dialog, text, badge = page.locator("#pasteDialog"), page.locator("#pasteText"), page.locator("#photoList img")
    with page.expect_file_chooser():
        page.press_button(page.get_by_role("button", name="Photo", exact=True))
    with page.expect_response("**/api/photos/text") as reply:
        page.locator("#photoInput").set_input_files([photo, photo])
    assert reply.value.ok
    expect(dialog).to_be_visible()
    expect(page.locator("#pasteHeading")).to_have_text("Check the text")
    expect(badge).to_have_count(2)
    assert text.input_value().count("測試照片") == 2
    small = badge.first.bounding_box()["width"]
    page.press_button(page.locator("#photoList .photo").first)
    assert badge.first.bounding_box()["width"] > small
    assert_fits(page)
    page.press_button(page.get_by_role("button", name="Remove photo 2"))
    expect(badge).to_have_count(1)

    text.fill("展覽說明\n他在銀行工作。")
    page.press_button(dialog.get_by_role("button", name="Add", exact=True))
    image = page.frame_locator("#viewer").locator("figure img")
    expect(image).to_have_count(1)
    assert page.evaluate("viewer.contentDocument.querySelector('figure img').naturalWidth") > 0
    expect(page.locator("#articleList .title")).to_contain_text("展覽說明")
    expect(badge).to_have_count(0)
    assert page.problems == []

    # Not a photo
    broken = tmp_path / "broken.jpg"
    broken.write_text("x")
    page.locator("#photoInput").set_input_files(broken)
    expect(page.locator("#status")).to_contain_text("can't be opened")
    expect(dialog).to_be_hidden()


def test_edit(page, tmp_path):
    photo = tmp_path / "photo.png"
    page.screenshot(path=photo)
    dialog, text = page.locator("#pasteDialog"), page.locator("#pasteText")
    frame, edit = page.frame_locator("#viewer"), page.get_by_role("button", name='Edit "手冊"')
    save = dialog.get_by_role("button", name="Save", exact=True)
    cancel = dialog.get_by_role("button", name="Cancel")
    marks = "[...viewer.contentDocument.querySelectorAll('mark')].map(m => clean(m.textContent))"

    def library():
        if not page.locator("#pasteBtn").is_visible():
            page.press_button(page.get_by_role("button", name="Open sidebar"))

    # A draft of another article isn't mixed up with the edited one
    text.evaluate("box => box.value = '草稿'")
    saved = page.evaluate("""() => api("/api/articles/text", json("POST", { title: "手冊", text:
        "他在銀行工作。\\n第二段 & <b>。\\n" + "很長的一段。\\n".repeat(60), gemini: false })).then(r => r.json())""")
    page.reload()
    expect(page.locator("#articleList .title")).to_have_count(1)
    page.evaluate("id => openArticle(id)", saved["id"])
    expect(frame.locator("p")).to_have_count(62)
    expect(page.locator("#status")).to_be_empty()  # loaded
    select(page, "p", 2, 4)
    with page.expect_response("**/api/notes/*"):
        page.press_button(page.locator("#highlightBtn"))
    expect(frame.locator("mark").first).to_be_visible()
    page.evaluate("viewer.contentWindow.scrollTo(0, 300)")
    text.evaluate("box => box.value = '草稿'")

    library()
    page.press_button(edit)
    expect(page.locator("#pasteHeading")).to_have_text("Edit article")
    assert text.input_value().startswith("他在銀行工作。\n第二段 & <b>。\n很長的一段。\n")
    with page.expect_response("**/api/photos/text"):
        page.locator("#photoInput").set_input_files(photo)
    expect(page.locator("#photoList img")).to_have_count(1)
    assert text.input_value().endswith("很長的一段。\n測試照片\n這是假的文字，因為 FAKE_AI 已開啟。")
    assert_fits(page)

    # Leaving asks first, and brings the draft back
    page.once("dialog", lambda d: d.dismiss())
    page.press_button(cancel)
    expect(dialog).to_be_visible()
    page.once("dialog", lambda d: d.accept())
    page.press_button(cancel)
    expect(dialog).to_be_hidden()
    expect(text).to_have_value("草稿")
    expect(page.locator("#photoList img")).to_have_count(0)

    # A failed save keeps the changes on screen
    page.press_button(edit)
    expect(dialog).to_be_visible()
    text.fill("新的第一段。\n" + text.input_value())
    with page.expect_response("**/api/photos/text"):
        page.locator("#photoInput").set_input_files(photo)
    expect(save).to_be_enabled()
    page.route("**/api/articles/*/text", lambda route: route.fulfill(status=409, json={"detail": "Changed"}))
    page.press_button(save)
    expect(page.locator("#pasteStatus")).to_have_text("Changed")
    expect(dialog).to_be_visible()
    page.unroute("**/api/articles/*/text")
    page.problems.clear()
    page.press_button(save)
    expect(dialog).to_be_hidden()
    expect(frame.locator("p")).to_have_count(65)
    expect(frame.locator("figure img")).to_have_count(1)
    expect(frame.locator("mark").first).to_be_visible()
    assert "".join(page.evaluate(marks)) == "銀行"
    assert page.evaluate("viewer.contentWindow.scrollY") == 300
    expect(page.locator("#articleList li")).to_have_count(1)
    expect(text).to_have_value("草稿")

    # A highlight whose text is gone stays in the list
    library()
    page.press_button(edit)
    expect(page.locator("#photoList img")).to_have_count(1)
    text.fill("完全不同。")
    page.press_button(save)
    expect(frame.locator("p")).to_have_count(1)
    expect(frame.locator("mark")).to_have_count(0)
    expect(frame.locator("figure img")).to_have_count(1)
    expect(page.locator("#noteCount")).to_have_text("1")
    assert page.problems == []
