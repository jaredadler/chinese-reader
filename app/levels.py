"""Estimates how hard an article is, from the word lists of the TOCFL and HSK tests.

For each test, this finds how much of the text the words up to each level cover. The page
names the first level that covers 90%. With that rule, official TOCFL mock tests come out
at the level they are for, give or take one.
"""
import functools
import gzip
import re
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup

from . import words
from .dictionary import HAN

TESTS = ("tocfl", "hsk")
COUNT = 7  # levels in each test; HSK has one list for levels 7 to 9
ENOUGH = 20  # characters; less text says nothing about its level
BLOCKS = ("h1, h2, h3, h4, h5, h6, p, li, dt, dd, div, td, th, blockquote, figcaption, br")


@functools.cache
def _levels():
    """{word: (TOCFL level, HSK level)}, 0 where a test doesn't list the word."""
    with gzip.open(Path(__file__).parent / "levels.txt.gz", "rt", encoding="utf-8") as lines:
        return {word: (int(tocfl), int(hsk)) for word, tocfl, hsk in map(str.split, lines)}


def text_of(html):
    # Embedded fonts and photos can be many MB: drop them before parsing
    html = re.sub(r"(?is)<(style|script)\b.*?</\1\s*>", "", html)
    html = re.sub(r'"data:image/[^"]*"', '""', html)
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select("head, footer"):
        tag.decompose()
    for tag in soup.select(BLOCKS):  # a word never runs from one block into the next
        tag.insert_before("\n")
        tag.insert_after("\n")
    return re.sub("[\U000e0100-\U000e01ef]", "", soup.get_text())


def _pieces(word, test):
    """[(level, length)] of a word, split into the fewest listed words if it isn't listed."""
    best = [(0, 0, [])]  # for each length: (characters not listed, pieces, [(level, length)])
    for end in range(1, len(word) + 1):
        options = []
        for start in range(end):
            level = _levels().get(word[start:end], (0, 0))[test]
            if level or end - start == 1:
                missing, count, pieces = best[start]
                options.append((missing + (not level), count + 1, [*pieces, (level, end - start)]))
        best.append(min(options, key=lambda option: option[:2]))
    return best[-1][2]


def score(html):
    """{test: {"covers": [% of the text known at each level], "unlisted": %}}, or None.

    Words on neither list, mostly names, are left out of "covers".
    """
    found = Counter()
    for word in words.split(text_of(html)):
        for run in re.findall(f"{HAN}+", word.replace("臺", "台")):
            found[run] += 1
    scores = {}
    for test, name in enumerate(TESTS):
        sizes = Counter()
        for run, times in found.items():
            for level, length in _pieces(run, test):
                sizes[level] += length * times
        listed = sizes.total() - sizes[0]
        if listed < ENOUGH:
            return None
        scores[name] = {
            "covers": [
                round(100 * sum(sizes[i] for i in range(1, level + 1)) / listed, 1)
                for level in range(1, COUNT + 1)],
            "unlisted": round(100 * sizes[0] / sizes.total(), 1),
        }
    return scores
