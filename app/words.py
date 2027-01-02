"""Splits Chinese text into words with jieba, so a tap on a phone can select a whole word.

jieba's larger dictionary (jieba.txt.gz) covers Traditional Chinese but lacks words
like 台灣, so CC-CEDICT's are added. Combining them takes seconds: the Dockerfile runs
`python -m app.words` to save the result, and without that file it is done on first use.
"""
import functools
import gzip
import marshal
import re
import threading
from pathlib import Path

import jieba

from . import dictionary

JIEBA_FILE = Path(__file__).parent / "jieba.txt.gz"
SAVED = Path(__file__).parent / "words.bin"

_lock = threading.Lock()
_tokenizer = None


def _build():
    tokenizer = jieba.Tokenizer()
    with gzip.open(JIEBA_FILE) as lines:
        tokenizer.FREQ, tokenizer.total = tokenizer.gen_pfdict(lines)
    tokenizer.initialized = True  # or jieba would load its own, smaller dictionary
    for word in dictionary._cedict():
        if re.fullmatch(f"{dictionary.HAN}{{2,}}", word) and not tokenizer.FREQ.get(word):
            tokenizer.add_word(word)
    return tokenizer


def _load():
    global _tokenizer
    with _lock:
        if _tokenizer is None:
            if SAVED.exists():
                tokenizer = jieba.Tokenizer()
                tokenizer.FREQ, tokenizer.total = marshal.loads(SAVED.read_bytes())
                tokenizer.initialized = True
            else:
                tokenizer = _build()
            _tokenizer = tokenizer
    return _tokenizer


def split(text):
    """The words of a text, in order. Joined together they are the text again."""
    # HMM guesses words that are in no dictionary, and often wrongly (應多加)
    return list(_load().cut(text, HMM=False))


@functools.cache
def _ranks():
    """{word: its place among the most common words in Taiwan, from 1}"""
    lines = (Path(__file__).parent / "common_words.txt").read_text("utf-8").split()
    return {word: i for i, word in enumerate(lines, 1)}


def rank(word):
    """How common a word is: 1 for the most common, 0 if it isn't in the list.

    A compound of common words (國民政府) is as common as the rarest of them. Single
    characters don't count as parts, since they say little about the word.
    """
    word = word.replace("臺", "台")
    found = [_ranks()[word]] if word in _ranks() else []
    for i in range(2, len(word) - 1):
        first, rest = _ranks().get(word[:i]), rank(word[i:])
        if first and rest:
            found.append(max(first, rest))
    return min(found, default=0)


if __name__ == "__main__":
    built = _build()
    SAVED.write_bytes(marshal.dumps((built.FREQ, built.total)))
