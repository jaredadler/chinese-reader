"""Turns text the reader pasted into an HTML page with zhuyin."""
import asyncio
import functools
import html
import re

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


def split(title, text):
    """(title, paragraphs). Without a title, a short first line is used, or the start of a long one."""
    text = re.sub(rf"{CODES}|[\x00-\x08\x0b-\x1f\x7f\u200b\ufeff]", "", re.sub(r"\r\n?", "\n", text))
    paragraphs = [line for line in map(str.strip, text.split("\n")) if line]
    title = " ".join(re.sub(CODES, "", title).split())
    if not title and paragraphs:
        first = paragraphs[0]
        if len(first) <= TITLE_LENGTH and len(paragraphs) > 1 and not re.search("[。，；：]$", first):
            title = paragraphs.pop(0)
        else:
            title = re.split("[。！？；\n]", first)[0][:TITLE_LENGTH] or first[:TITLE_LENGTH]
    elif paragraphs and paragraphs[0] == title:  # the title was copied along with the text
        paragraphs.pop(0)
    return title, paragraphs


async def load(title, text, gemini, photos=()):
    """(title, annotated HTML), or None if there is no text.

    Photos (JPEGs in base64) go below the text, inside the HTML, so they are deleted with it.
    """

    def prepare():
        name, paragraphs = split(title, text)
        # Together, so that they are converted alike
        return to_traditional("\n".join([name, *paragraphs])).split("\n")

    title, *paragraphs = await asyncio.to_thread(prepare)
    if not paragraphs:
        return None
    heading, *annotated = await annotate.annotate([title, *paragraphs], gemini)
    body = [f"<p>{html.escape(p)}</p>" for p in annotated]
    body += [f'<figure><img src="data:image/jpeg;base64,{photo}" alt=""></figure>' for photo in photos]
    return title, page.render(title, heading, "\n".join(body))
