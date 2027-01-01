"""Dictionary lookups: 教育部《重編國語辭典修訂本》 through moedict.tw, and CC-CEDICT.

moedict.tw is asked over the network and gives zhuyin and Chinese definitions.
CC-CEDICT ships with the app (cedict.txt.gz) and gives English.
"""
import asyncio
import gzip
import hashlib
import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

CEDICT_FILE = Path(__file__).parent / "cedict.txt.gz"
MOEDICT_SOURCE = "教育部《重編國語辭典修訂本》 (CC BY-ND 3.0 TW), moedict.tw"
CEDICT_SOURCE = "CC-CEDICT (CC BY-SA 4.0)"

# A word, or a saying with one comma. Anything else is a passage, not an entry.
HAN = "[\u3007\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]"
WORD = re.compile(f"{HAN}{{1,12}}(?:，{HAN}{{1,12}})?")
PUNCTUATION = " \t\r\n　，。、；：？！「」『』（）《》〈〉…—,.;:?!()\"'“”‘’"


# ---------- pinyin to zhuyin ----------
INITIALS = dict(zip(
    "b p m f d t n l g k h j q x zh ch sh r z c s".split(), "ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙ"))
FINALS = dict(pair.split(":") for pair in (
    "a:ㄚ o:ㄛ e:ㄜ ê:ㄝ ai:ㄞ ei:ㄟ ao:ㄠ ou:ㄡ an:ㄢ en:ㄣ ang:ㄤ eng:ㄥ er:ㄦ ong:ㄨㄥ "
    "i:ㄧ ia:ㄧㄚ io:ㄧㄛ ie:ㄧㄝ iai:ㄧㄞ iao:ㄧㄠ iu:ㄧㄡ ian:ㄧㄢ in:ㄧㄣ iang:ㄧㄤ ing:ㄧㄥ iong:ㄩㄥ "
    "u:ㄨ ua:ㄨㄚ uo:ㄨㄛ uai:ㄨㄞ ui:ㄨㄟ uan:ㄨㄢ un:ㄨㄣ uang:ㄨㄤ ueng:ㄨㄥ "
    "ü:ㄩ üe:ㄩㄝ üan:ㄩㄢ ün:ㄩㄣ").split())
# Spellings used when there is no initial
STANDALONE = dict(pair.split(":") for pair in (
    "yi:i ya:ia yo:io ye:ie yai:iai yao:iao you:iu yan:ian yin:in yang:iang ying:ing yong:iong "
    "yu:ü yue:üe yuan:üan yun:ün wu:u wa:ua wo:uo wai:uai wei:ui wan:uan wen:un wang:uang "
    "weng:ueng").split())
TONES = {"1": "", "2": "ˊ", "3": "ˇ", "4": "ˋ"}


def _syllable(pinyin):
    match = re.fullmatch(r"([a-zü:ê]+)([1-5])", pinyin.lower())
    if not match:
        return None
    letters, tone = match[1].replace("u:", "ü"), match[2]
    if letters == "r":  # the ending of words like 一點兒
        return "ㄦ"
    if letters in STANDALONE:
        sound = FINALS[STANDALONE[letters]]
    elif letters in FINALS:
        sound = FINALS[letters]
    else:
        initial = letters[:2] if letters[:2] in INITIALS else letters[:1]
        final = letters[len(initial):]
        if initial in ("j", "q", "x") and final.startswith("u"):
            final = "ü" + final[1:]
        if initial not in INITIALS or final not in FINALS:
            return None
        silent_i = final == "i" and initial in ("zh", "ch", "sh", "r", "z", "c", "s")
        sound = INITIALS[initial] + ("" if silent_i else FINALS[final])
    return f"˙{sound}" if tone == "5" else sound + TONES[tone]


def zhuyin(pinyin):
    """'yin2 hang2' -> 'ㄧㄣˊ ㄏㄤˊ'. Anything that isn't pinyin is left as it is."""
    pinyin = re.sub(r"(?<=[1-5])(?=[A-Za-z])", " ", pinyin)  # 兛 is written qian1ke4
    return " ".join(_syllable(part) or part for part in pinyin.split())


# ---------- CC-CEDICT ----------
@lru_cache(maxsize=1)
def _cedict():
    words = {}
    with gzip.open(CEDICT_FILE, "rt", encoding="utf-8") as lines:
        for line in lines:
            if not line.startswith("#"):
                word, _, rest = line.rstrip().partition(" ")
                words.setdefault(word, []).append(rest)
    return words


@lru_cache(maxsize=1)
def word_list():
    """(gzipped words of two or more characters, one per line; a tag for this version)."""
    words = sorted(word for word in _cedict() if re.fullmatch(f"{HAN}{{2,}}", word))
    data = gzip.compress("\n".join(words).encode(), mtime=0)
    return data, hashlib.sha256(data).hexdigest()[:16]


def cedict(word):
    """[(zhuyin, [English meanings])], one per reading."""
    entries = []
    for line in _cedict().get(word, []):
        match = re.fullmatch(r"\S+ \[([^\]]*)\] /(.*)/", line)
        if not match:
            continue
        pinyin, text = match.groups()
        taiwan = re.search(r"Taiwan pr\. \[([^\]]+)\]", text)
        if taiwan and len(taiwan[1].split()) == len(pinyin.split()):
            pinyin = taiwan[1]
        text = re.sub(rf"({HAN}+)\|{HAN}+", r"\1", text)  # 臺灣|台湾 -> 臺灣
        text = re.sub(r"\[([^\]]+)\]", lambda m: f"[{zhuyin(m[1])}]", text)
        entries.append((zhuyin(pinyin), text.split("/")))
    return entries


# ---------- moedict.tw ----------
_transport = None  # replaced in tests


async def moedict(word):
    """[(zhuyin, [definitions])], one per reading. Empty if missing or unreachable."""
    if os.environ.get("MOEDICT") == "off":
        return []
    spellings = [word]
    if "台" in word:  # the ministry's dictionary files 台灣 under 臺灣
        spellings.append(word.replace("台", "臺"))
    try:
        async with httpx.AsyncClient(timeout=4, transport=_transport) as client:
            for spelling in spellings:
                res = await client.get(f"https://www.moedict.tw/uni/{quote(spelling)}")
                if res.status_code == 404:
                    continue
                res.raise_for_status()
                return [
                    (reading.get("bopomofo", ""), [_moe_definition(d) for d in reading["definitions"]])
                    for reading in res.json()["heteronyms"] if reading.get("definitions")
                ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as err:
        # Type only: the message contains the word
        log.warning("moedict.tw lookup failed: %s", type(err).__name__)
    return []


def _moe_definition(definition):
    kind = f"［{definition['type']}］" if definition.get("type") else ""
    return kind + definition.get("def", "") + "".join(definition.get("example", []))


# ---------- both ----------
def _numbered(items):
    return "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1)) if len(items) > 1 else items[0]


async def define(text):
    """The entry as plain text, or None if neither dictionary has it."""
    word = text.strip(PUNCTUATION)
    if not WORD.fullmatch(word):
        return None
    chinese, english = await asyncio.gather(moedict(word), asyncio.to_thread(cedict, word))
    if not chinese and not english:
        return None

    parts, sources = [], []
    for reading, definitions in chinese:
        parts.append(f"{reading}\n{_numbered(definitions)}")
    if chinese:
        sources.append(MOEDICT_SOURCE)
    if english:
        # With a single reading the ministry's zhuyin above already covers it
        show_reading = len(chinese) != 1 or len(english) != 1
        entries = [
            (f"{reading}\n" if show_reading else "") + _numbered(meanings)
            for reading, meanings in english
        ]
        if chinese:
            entries[0] = f"English\n{entries[0]}"
        parts += entries
        sources.append(CEDICT_SOURCE)
    return "\n\n".join(parts) + "\n\n—\n" + "\n".join(sources)
