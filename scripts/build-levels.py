"""Makes app/levels.txt.gz: each word with its TBCL (TOCFL) and HSK level, 0 if not listed.

    uv run --with openpyxl python scripts/build-levels.py TBCL.xlsx hsk2025_words.tsv

- TBCL.xlsx: 「TBCL華語文詞表2026修訂版」 from https://coct.naer.edu.tw/page.jsp?ID=41
- hsk2025_words.tsv: src/hsk30/data/ in https://github.com/harukicoder/hsk30

The HSK list is in simplified characters and TBCL in traditional; CC-CEDICT converts each
into the other, so both kinds of article can be scored.
"""
import gzip
import re
import sys
from collections import defaultdict
from pathlib import Path

import openpyxl

APP = Path(__file__).parent.parent / "app"
other = defaultdict(set)  # a word in simplified characters -> in traditional, and back
with gzip.open(APP / "cedict.txt.gz", "rt", encoding="utf-8") as lines:
    for line in lines:
        if not line.startswith("#"):
            traditional, simplified = line.split()[:2]
            other[simplified].add(traditional)
            other[traditional].add(simplified)
levels = defaultdict(lambda: [0, 0])


def add(word, test, level):
    for form in {word, *other[word]}:
        form = form.replace("臺", "台")
        if re.fullmatch("[〇㐀-鿿\U00020000-\U0003ffff]+", form):
            levels[form][test] = min(level, levels[form][test] or level)


def forms(cell):
    """爸爸／爸 and 本1 and 有（一）點 are written as in a text."""
    for part in re.split("[／/、]", cell or ""):
        part = re.sub(r"[\d～\s]", "", part)
        yield re.sub("[（(].*?[)）]", "", part)
        yield re.sub("[（()）]", "", part)


for sheet in openpyxl.load_workbook(sys.argv[1], read_only=True):
    for row in sheet.iter_rows(min_row=2, values_only=True):
        level = int(re.search(r"第(\d)", row[2])[1])
        # Column 6 has other spellings, except in the sheet of affixes
        for word in [*forms(row[1]), *(forms(row[5]) if len(row) > 5 else ())]:
            add(word, 0, level)
for line in Path(sys.argv[2]).read_text("utf-8").splitlines():
    if not line.startswith(("#", "word")):
        word, level = line.split("\t")[:2]
        add(word, 1, int(level))

text = "".join(f"{word} {tbcl} {hsk}\n" for word, (tbcl, hsk) in sorted(levels.items()))
(APP / "levels.txt.gz").write_bytes(gzip.compress(text.encode(), 9, mtime=0))
print(len(levels), "words")
