"""Build the Savantly BI brand files in config/savantly_brand/.

Usage: uv run --with fonttools python -I scripts/make_brand_assets.py <font dir> config/savantly_brand
       rsvg-convert -w 32 -h 32 config/savantly_brand/mark.svg -o config/savantly_brand/favicon-32.png
       rsvg-convert -w 180 -h 180 config/savantly_brand/mark.svg -o config/savantly_brand/apple-touch-icon.png

<font dir> holds Poppins-Bold.ttf and Poppins-SemiBold.ttf from github.com/google/fonts (ofl/poppins,
SIL Open Font License). The logo holds the letters as outlines, so no font file ships in the image.
Colors: cyan #04e5e5 (the Savantly site), ink #121212, teal #007c7c (5.0:1 against white).
"""
import sys
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

font_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
CYAN, INK, TEAL, WHITE = "#04e5e5", "#121212", "#007c7c", "#ffffff"

MARK = (f'<rect width="64" height="64" rx="14" fill="{CYAN}"/>'
        f'<rect x="14" y="34" width="9" height="16" rx="2" fill="{INK}"/>'
        f'<rect x="27.5" y="26" width="9" height="24" rx="2" fill="{INK}"/>'
        f'<rect x="41" y="18" width="9" height="32" rx="2" fill="{INK}"/>')

def text_path(font_file, text, x0, baseline, cap):
    font = TTFont(font_file)
    gs, cmap, hmtx = font.getGlyphSet(), font.getBestCmap(), font["hmtx"]
    scale = cap / font["OS/2"].sCapHeight
    pen = SVGPathPen(gs)
    x = x0
    for ch in text:
        name = cmap[ord(ch)]
        gs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, x, baseline)))
        x += hmtx[name][0] * scale
    return pen.getCommands(), x

def logo(word, accent):
    cap, baseline = 30, 47
    d1, x = text_path(font_dir / "Poppins-Bold.ttf", "Savantly", 78, baseline, cap)
    d2, x = text_path(font_dir / "Poppins-SemiBold.ttf", "BI", x + 10, baseline, cap)
    w = round(x + 2)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} 64" width="{w}" height="64" '
            f'role="img" aria-label="Savantly BI"><title>Savantly BI</title>{MARK}'
            f'<path fill="{word}" d="{d1}"/><path fill="{accent}" d="{d2}"/></svg>\n')

(out / "logo-light.svg").write_text(logo(INK, TEAL))
(out / "logo-dark.svg").write_text(logo(WHITE, CYAN))
(out / "mark.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64" role="img" aria-label="Savantly BI"><title>Savantly BI</title>{MARK}</svg>\n')
print("ok")
