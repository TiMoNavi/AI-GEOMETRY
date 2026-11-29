#!/usr/bin/env python3
"""Create a distinct, Cathode-inspired icon for the experiment-12 demo app."""

from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "HouseCapture/Assets.xcassets/AppIcon.appiconset/AppIcon.png"
SCALE = 2
SIZE = 1024
image = Image.new("RGB", (SIZE * SCALE, SIZE * SCALE), "#0b0e0f")
draw = ImageDraw.Draw(image, "RGBA")


def pts(points):
    return [(int(x * SCALE), int(y * SCALE)) for x, y in points]


def line(points, fill, width=2):
    draw.line(pts(points), fill=fill, width=width * SCALE, joint="curve")


# A room drawn as measured planes, rather than the original app's house icon.
a, b, c, d = (164, 616), (493, 418), (860, 613), (531, 818)
left_up, back_up, right_up = (164, 333), (493, 160), (860, 340)
draw.polygon(pts([a, b, back_up, left_up]), fill=(24, 34, 36, 255))
draw.polygon(pts([b, c, right_up, back_up]), fill=(30, 40, 41, 255))
draw.polygon(pts([a, b, c, d]), fill=(20, 28, 29, 255))
for segment in ([a, b, c, d, a], [left_up, back_up, right_up], [left_up, a], [back_up, b], [right_up, c]):
    line(segment, (147, 172, 169, 190), 4)
for i in range(1, 5):
    t = i / 5
    line([(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t),
          (d[0] + (c[0] - d[0]) * t, d[1] + (c[1] - d[1]) * t)], (89, 121, 121, 65), 2)
    line([(a[0] + (d[0] - a[0]) * t, a[1] + (d[1] - a[1]) * t),
          (b[0] + (c[0] - b[0]) * t, b[1] + (c[1] - b[1]) * t)], (89, 121, 121, 65), 2)

# The three outlines show observed points, surface grid, then inferred structure.
for i, color in enumerate(((91, 132, 131, 160), (130, 166, 163, 145), (203, 218, 214, 160))):
    inset = 48 + 23 * i
    line([(a[0] + inset, a[1] - 30 - 14 * i),
          (b[0], b[1] + inset / 2),
          (c[0] - inset, c[1] - 25 - 14 * i)], color, 3)

rng = random.Random(12)
for _ in range(165):
    u, v = rng.random(), rng.random()
    x = int((1 - u) * (1 - v) * a[0] + u * (1 - v) * b[0] + u * v * c[0] + (1 - u) * v * d[0])
    y = int((1 - u) * (1 - v) * a[1] + u * (1 - v) * b[1] + u * v * c[1] + (1 - u) * v * d[1])
    r = rng.choice((1, 2, 2, 3)) * SCALE
    draw.ellipse((x * SCALE - r, y * SCALE - r, x * SCALE + r, y * SCALE + r),
                 fill=(202, 227, 222, rng.randint(90, 190)))

# One moving handset and its field of view carry the timeline's warm accent.
origin = (385, 680)
draw.polygon(pts([origin, (392, 475), (610, 515)]), fill=(232, 160, 100, 37))
line([origin, (392, 475)], (244, 181, 122, 220), 4)
line([origin, (610, 515)], (244, 181, 122, 220), 4)
line([(242, 770), (275, 730), (321, 702), origin], (244, 181, 122, 225), 8)
for x, y in [(242, 770), (321, 702), origin]:
    r = 9 * SCALE
    draw.ellipse((x * SCALE - r, y * SCALE - r, x * SCALE + r, y * SCALE + r),
                 fill=(255, 196, 139, 255))
draw.rounded_rectangle((350 * SCALE, 621 * SCALE, 397 * SCALE, 703 * SCALE),
                       radius=10 * SCALE, fill=(244, 181, 122, 255),
                       outline=(255, 223, 188, 255), width=2 * SCALE)
draw.rounded_rectangle((357 * SCALE, 629 * SCALE, 390 * SCALE, 686 * SCALE),
                       radius=3 * SCALE, fill=(25, 29, 29, 255))

font_path = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
font = ImageFont.truetype(font_path, 150 * SCALE)
draw.text((722 * SCALE, 70 * SCALE), "12", font=font, fill=(234, 232, 225, 240))

OUT.parent.mkdir(parents=True, exist_ok=True)
image.resize((SIZE, SIZE), Image.Resampling.LANCZOS).save(OUT, optimize=True)
print(OUT)
