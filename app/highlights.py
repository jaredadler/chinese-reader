"""Keeps highlights on their words when an article's text is edited.

A highlight is saved as a start and an end in the page's text, counted as JavaScript
does: in UTF-16 units, with the reading codes included.
"""
import re
from bisect import bisect_right
from difflib import SequenceMatcher
from itertools import accumulate

CHARACTER = re.compile("(.)([\U000e0100-\U000e01ef]?)", re.S)  # with its reading code


def _match(old, new):
    """{position in old: position in new} of the characters that stayed."""
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    end = 0
    while end < min(len(old), len(new)) - start and old[-1 - end] == new[-1 - end]:
        end += 1
    kept = {i: i for i in range(start)}
    kept |= {len(old) - i: len(new) - i for i in range(1, end + 1)}
    blocks = SequenceMatcher(None, old[start:len(old) - end], new[start:len(new) - end]).get_matching_blocks()
    for a, b, size in blocks:
        kept |= {start + a + i: start + b + i for i in range(size)}
    return kept


def _match_lines(old, new):
    """The same for lists of lines. Comparing whole lines first is much faster."""
    def starts(lines):
        return [0, *accumulate(len(line) + 1 for line in lines)]

    old_starts, new_starts = starts(old), starts(new)
    kept = {}
    for kind, a, a_end, b, b_end in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if kind == "equal":
            shift = new_starts[b] - old_starts[a]
            kept |= {i: i + shift for i in range(old_starts[a], old_starts[a_end])}
        elif kind == "replace":
            inside = _match("\n".join(old[a:a_end]), "\n".join(new[b:b_end]))
            kept |= {old_starts[a] + i: new_starts[b] + j for i, j in inside.items()}
    return kept


def move(old, new, spans):
    """Where each (start, end) in the old page is in the new one, or None if its text is gone.

    Pages are lists of lines, with reading codes. Both begin with an empty line, as the HTML does.
    """
    def parse(lines):
        characters = CHARACTER.findall("\n".join(lines))
        units = [len((char + code).encode("utf-16-le")) // 2 for char, code in characters]
        return "".join(char for char, _ in characters).split("\n"), [0, *accumulate(units)]

    old_lines, old_units = parse(old)
    new_lines, new_units = parse(new)
    kept = _match_lines(old_lines, new_lines)
    moved = []
    for start, end in spans:
        first, last = bisect_right(old_units, start) - 1, bisect_right(old_units, end - 1) - 1
        found = [kept[i] for i in range(first, last + 1) if i in kept]
        size = last + 1 - first
        # A few characters that happen to match are not the highlighted text
        if 2 * len(found) > size and found[-1] - found[0] < 2 * size:
            moved.append((new_units[found[0]], new_units[found[-1] + 1]))
        else:
            moved.append(None)
    return moved
