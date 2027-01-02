"""Chooses a zhuyin reading for each Chinese character and writes it as an invisible code.

The bpmfvs fonts draw zhuyin beside each character. A plain character shows its usual
reading; a code after it (U+E01E1 and up) picks another. Words that McBopomofo's
dictionary reads in only one way are settled by it. Gemini chooses the rest from the
sentence, and if it can't, the usual reading stays.
"""
import asyncio
import gzip
import logging
import re
from pathlib import Path

from . import ai, words
from .dictionary import HAN

log = logging.getLogger(__name__)

FOLDER = Path(__file__).parent
CHUNK = 1500  # characters sent to Gemini at a time
AT_ONCE = 6
TIME_LIMIT = 180  # seconds for all of Gemini's choices


def _load():
    """({character: {reading: code}}, usual first; {word: [readings of its characters]})"""
    codes, phrases = {}, {}
    with gzip.open(FOLDER / "readings.txt.gz", "rt", encoding="utf-8") as lines:
        for line in lines:
            if line.startswith("#"):
                continue
            key, _, written = line.rstrip("\n").partition(" ")
            char, _, reading = key.partition("-")
            if reading and reading != "na":
                codes.setdefault(char, {})[reading] = written[len(char):]
    for char, readings in codes.items():
        codes[char] = dict(sorted(readings.items(), key=lambda item: item[1]))
    with gzip.open(FOLDER / "phrases.txt.gz", "rt", encoding="utf-8") as lines:
        for line in lines:
            word, *readings = line.split()
            if len(word) > 1 and len(word) == len(readings):
                phrases.setdefault(word, []).append(readings)
    return codes, phrases


def _candidates(text, codes, phrases):
    """For each character of a text, its possible readings, likeliest first."""
    found = [[] for _ in text]
    for run in re.finditer(f"{HAN}+", text):
        at = run.start()
        for word in words.split(run[0]):
            while word:
                size = next(n for n in range(len(word), 0, -1) if n == 1 or word[:n] in phrases)
                for i, char in enumerate(word[:size]):
                    known = list(codes.get(char, ()))
                    wanted = [r[i] for r in phrases.get(word[:size], ())]
                    # A reading the font lacks can't be shown
                    usable = [r for r in dict.fromkeys(wanted) if r in known]
                    found[at + i] = usable or (known[:1] if wanted else known)
                at += size
                word = word[size:]
    return found


def _chunks(texts, candidates):
    """[(passage with the open characters numbered, {number: (text, position)})]"""
    chunks, passage, marks = [], "", {}
    for t, text in enumerate(texts):
        # Long paragraphs are cut after a sentence
        for part in re.finditer(r"[^。！？；\n]*[。！？；\n]?", text):
            for i in range(part.start(), part.end()):
                passage += text[i]
                if len(candidates[t][i]) > 1:
                    marks[len(marks) + 1] = (t, i)
                    passage += f"[{len(marks)}]"
            if len(passage) > CHUNK:
                chunks.append((passage, marks))
                passage, marks = "", {}
        passage += "\n"
    chunks.append((passage, marks))
    return [(passage, marks) for passage, marks in chunks if marks]


async def _ask_gemini(texts, candidates):
    limit = asyncio.Semaphore(AT_ONCE)

    async def ask(passage, marks):
        options = {texts[t][i]: [] for t, i in marks.values()}
        for t, i in marks.values():
            options[texts[t][i]] = list(dict.fromkeys(options[texts[t][i]] + candidates[t][i]))
        async with limit:
            chosen = await ai.choose_readings(passage, options)
        for number, reading in chosen.items():
            t, i = marks.get(number, (None, None))
            if t is not None and reading in candidates[t][i]:
                candidates[t][i] = [reading]

    jobs = [asyncio.create_task(ask(*chunk)) for chunk in _chunks(texts, candidates)]
    if not jobs:
        return
    done, late = await asyncio.wait(jobs, timeout=TIME_LIMIT)
    for job in late:
        job.cancel()
    failed = len(late) + sum(1 for job in done if job.exception())
    if failed:
        log.warning("Gemini chose no readings for %d of %d passages", failed, len(jobs))


async def annotate(texts, gemini=True):
    """The same texts, with a code after each character whose reading isn't the usual one.

    Without Gemini, characters the dictionary can't settle keep their usual reading.
    """

    def prepare():
        codes, phrases = _load()
        return codes, [_candidates(text, codes, phrases) for text in texts]

    codes, candidates = await asyncio.to_thread(prepare)
    if gemini:
        await _ask_gemini(texts, candidates)
    return [
        "".join(char + (codes[char][c[0]] if c else "") for char, c in zip(text, found))
        for text, found in zip(texts, candidates)
    ]
