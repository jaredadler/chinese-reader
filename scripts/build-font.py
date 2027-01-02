"""Makes static/fonts/BpmfReaderKai.woff2. Needs fonttools and brotli; takes a few minutes.

    python scripts/build-font.py BpmfZihiKaiStd-Regular.ttf static/fonts/BpmfReaderKai.woff2

The source is https://github.com/ButTaiwan/bpmfvs. Its ss10 feature draws a character
without zhuyin, but only if the character has its usual reading. This adds the others.
"""
import re
import sys

from fontTools.ttLib import TTFont

NAME = "Bpmf Reader Kai"

font = TTFont(sys.argv[1])
gsub = font["GSUB"].table
glyphs = set(font.getGlyphOrder())
lookups = {
    i for record in gsub.FeatureList.FeatureRecord if record.FeatureTag == "ss10"
    for i in record.Feature.LookupListIndex
}
added = {
    glyph: f"{match[1]}.ss00" for glyph in glyphs
    if (match := re.fullmatch(r"(.+)\.ss(?!00)\d\d", glyph)) and f"{match[1]}.ss00" in glyphs
}
for i in lookups:
    table = gsub.LookupList.Lookup[i].SubTable[0]
    getattr(table, "ExtSubTable", table).mapping.update(added)

for record in font["name"].names:  # a changed font needs its own name
    if record.nameID in (1, 3, 4, 16):
        record.string = NAME
    elif record.nameID == 6:
        record.string = NAME.replace(" ", "")
font.flavor = "woff2"
font.save(sys.argv[2])
print(f"{len(added)} readings added to ss10")
