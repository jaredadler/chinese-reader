"""Turns text the reader pasted into an HTML page with zhuyin."""
import asyncio
import functools
import html
import re
from typing import NamedTuple

import opencc

from . import annotate, page

TITLE_LENGTH = 60
CODES = "[\U000e0100-\U000e01ef]"


@functools.cache
def _converter(name):
    return opencc.OpenCC(name)


def _changes(text, name):
    return sum(a != b for a, b in zip(text, _converter(name).convert(text)))


def to_traditional(text):
    """Simplified text in Taiwan's characters, with the same words. Other text is unchanged."""
    # Converting traditional text would damage it: 里長 would become 裡長
    if _changes(text, "s2t") <= _changes(text, "t2s"):
        return text
    return _converter("s2tw").convert(text)


def split(title, text, fresh=True):
    """(title, paragraphs). Without a title, a short first line is used, or the start of a long one.

    Fresh text may have been copied along with its title, which is then left out.
    """
    text = re.sub(rf"{CODES}|[\x00-\x08\x0b-\x1f\x7f\u200b\ufeff]", "", re.sub(r"\r\n?", "\n", text))
    paragraphs = [line for line in map(str.strip, text.split("\n")) if line]
    title = " ".join(re.sub(CODES, "", title).split())
    if not title and paragraphs:
        first = paragraphs[0]
        if len(first) <= TITLE_LENGTH and len(paragraphs) > 1 and not re.search("[。，；：]$", first):
            title = paragraphs.pop(0)
        else:
            title = re.split("[。！？；\n]", first)[0][:TITLE_LENGTH] or first[:TITLE_LENGTH]
    elif fresh and paragraphs and paragraphs[0] == title:
        paragraphs.pop(0)
    return title, paragraphs


# The page is made of these lines and nothing else, so its text can be read back
PAGE = re.compile(rb"BpmfReaderKai\.woff2.*<body>\n<h1>([^<]*)</h1>\n(.*)\n</body>\n</html>\n\Z", re.S)
PHOTO = re.compile(rb'<figure><img src="data:image/jpeg;base64,([A-Za-z0-9+/=]*)" alt=""></figure>')
PARAGRAPH = re.compile(rb"<p>([^<]*)</p>")


class Saved(NamedTuple):
    lines: list  # the heading and the paragraphs, with reading codes
    photos: list  # JPEGs in base64, as bytes


def parse(page_html: bytes):
    """What a page made here holds, or None for any other page."""
    found = PAGE.search(page_html)
    if not found:
        return None
    lines, photos = [found[1]], []
    for line in found[2].split(b"\n"):
        if photo := PHOTO.fullmatch(line):
            photos.append(photo[1])
        elif (paragraph := PARAGRAPH.fullmatch(line)) and not photos:
            lines.append(paragraph[1])
        else:
            return None
    return Saved([html.unescape(line.decode()) for line in lines], photos)


def _page(title, heading, paragraphs, photos):
    """Photos go below the text, inside the HTML, so they are deleted with it."""
    made = page.render(title, heading, "\n".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)).encode()
    # Added as bytes: in a string with Chinese, each of their characters would take 4
    text, end = made.rsplit(b"\n</body>", 1)
    figures = [b'\n<figure><img src="data:image/jpeg;base64,%b" alt=""></figure>' % photo for photo in photos]
    return b"".join([text, *figures, b"\n</body>", end])


async def load(title, text, gemini, photos=()):
    """(title, annotated HTML), or None if there is no text. Photos are JPEGs in base64, as bytes."""

    def prepare():
        name, paragraphs = split(title, text)
        # Together, so that they are converted alike
        return to_traditional("\n".join([name, *paragraphs])).split("\n")

    title, *paragraphs = await asyncio.to_thread(prepare)
    if not paragraphs:
        return None
    heading, *annotated = await annotate.annotate([title, *paragraphs], gemini)
    return title, _page(title, heading, annotated, photos)


async def edit(saved, title, text, gemini, photos):
    """Like load, for a page saved before. Lines that stayed the same keep their zhuyin."""
    title, paragraphs = split(title, text, fresh=not title.strip())
    if not paragraphs:
        return None
    lines = [title, *paragraphs]
    known = {re.sub(CODES, "", line): line for line in reversed(saved.lines)}
    new = [line for line in dict.fromkeys(lines) if line not in known]
    if new:
        # Only these: converting the traditional text again could damage it
        converted = (await asyncio.to_thread(to_traditional, "\n".join(new))).split("\n")
        annotated = await annotate.annotate(converted, gemini)
        known |= zip(new, annotated)
    heading, *annotated = [known[line] for line in lines]
    return re.sub(CODES, "", heading), _page(re.sub(CODES, "", heading), heading, annotated, photos)
