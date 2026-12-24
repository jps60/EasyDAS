"""Draws the name for the corner of the window, like a raised metal badge: python tools/make_wordmark.py besley.ttf

Needs Pillow. Besley is an open typeface in the style of Clarendon (SIL Open Font License,
github.com/indestructible-type/Besley).
"""
import base64
import math
import sys
import textwrap
import zlib

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CAP, STRETCH = 76, 1.34  # height of the capitals, four times what is needed; and how much wider than the font
EDGE = 5.0  # width of the slope around each letter, in the same units
font = ImageFont.truetype(sys.argv[1], 400)
font.set_variation_by_axes([640])
im, x = Image.new("L", (4000, 700), 0), 40
for ch in "EasyDAS":
    ImageDraw.Draw(im).text((x, 100), ch, font=font, fill=255)
    x += font.getlength(ch) + 12
im = im.crop(im.getbbox())
box = font.getbbox("E")
k = CAP / (box[3] - box[1])
im = im.resize((round(im.width * k * STRETCH), round(im.height * k)), Image.LANCZOS)
shape = Image.new("L", (im.width + 24, im.height + 24), 0)
shape.paste(im, (8, 8))
w, h = shape.size

# The letters stand out from the case: flat on top, sloping at the edge, lit from above and a little from the left.
height = shape.filter(ImageFilter.GaussianBlur(EDGE / 2)).load()
light = Image.new("L", (w, h))
put = light.load()
for yy in range(h):
    for xx in range(w):
        dx = (height[min(w - 1, xx + 1), yy] - height[max(0, xx - 1), yy]) / 255 * EDGE
        dy = (height[xx, min(h - 1, yy + 1)] - height[xx, max(0, yy - 1)]) / 255 * EDGE
        n = math.sqrt(dx * dx + dy * dy + 1)
        lit = (0.42 * dx + 0.80 * dy + 0.43) / n  # 0.43 on the flat top
        t = (yy - 8) / CAP
        brushed = 0.70 - 0.20 * t + (0.10 if t < 0.46 else 0.0)  # silver, with the soft band of a reflection
        put[xx, yy] = max(0, min(255, round(255 * (brushed + (0.75 if lit > 0.43 else 0.95) * (lit - 0.43)))))
planes = b"".join(p.point(lambda v: v // 17 * 17).tobytes() for p in (shape, light))
data = base64.b85encode(zlib.compress(planes, 9)).decode()
with open("easydas/wordmark.py", "w", encoding="utf-8") as f:
    f.write('"""Made by tools/make_wordmark.py: where the letters of the name are, then how bright. Four times too large."""\n'
            f"SIZE = {(w, h)}\nDATA = (\n" + "\n".join(f"    {p!r}" for p in textwrap.wrap(data, 110)) + "\n)\n")
print((w, h), len(data))
