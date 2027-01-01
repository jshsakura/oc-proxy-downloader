"""Make the app's Korean font from IBM Plex Sans KR.

Its hinting bends Hangul strokes at the sizes the app uses. Only Windows obeys
hinting, so the text looked broken there and nowhere else. This drops it.
The licence reserves the name "Plex" for the original, so the result is renamed.

    uv run --with fonttools client/tool/smooth_fonts.py IBMPlexSansKR-*.ttf
"""
import sys
from pathlib import Path

from fontTools.ttLib import TTFont, newTable

OUT = Path(__file__).parent.parent / "assets" / "fonts"
FAMILY = "Ocproxy Sans KR"

for source in map(Path, sys.argv[1:]):
    weight = source.stem.rsplit("-", 1)[1]
    font = TTFont(source)
    for table in ("fpgm", "prep", "cvt ", "hdmx", "VDMX", "LTSH", "DSIG"):
        if table in font:
            del font[table]
    glyphs = font["glyf"]
    for name in glyphs.keys():
        glyphs[name].removeHinting()
    font["maxp"].maxSizeOfInstructions = 0
    font["gasp"] = newTable("gasp")
    font["gasp"].version, font["gasp"].gaspRange = 1, {0xFFFF: 0x000A}  # smooth, never fitted to pixels
    names = {1: f"{FAMILY} {weight}", 2: "Regular", 3: f"{FAMILY} {weight} 1", 4: f"{FAMILY} {weight}",
             6: f"OcproxySansKR-{weight}", 16: FAMILY, 17: weight}
    table = font["name"]
    table.names = [n for n in table.names if n.nameID in (0, 13, 14)]
    for number, text in names.items():
        table.setName(text, number, 3, 1, 0x409)
    font.save(OUT / f"OcproxySansKR-{weight}.ttf")
