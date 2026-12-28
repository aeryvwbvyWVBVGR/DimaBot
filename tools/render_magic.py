"""Rebuild assets/magic.mp4 locally with Python, Pillow, Noto Color Emoji and ffmpeg.

Run python3 tools/render_magic.py [path/to/NotoColorEmoji.ttf] from the checkout.
The bot only needs the finished file. No chat images, user data or audio are used.
"""
from functools import lru_cache
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from magic import TICKS, FRAMES, SHRINK, END, FPS

SIZE = 512
BACKGROUND = "#10121e"
font = ImageFont.truetype(sys.argv[1] if len(sys.argv) > 1 else "NotoColorEmoji.ttf", 109)


@lru_cache(None)
def sprite(symbol):
    icon = Image.new("RGBA", (160, 160))
    ImageDraw.Draw(icon).text((6, 6), symbol, font=font, embedded_color=True)
    icon = icon.crop(icon.getbbox())
    icon.thumbnail((47, 45), Image.Resampling.LANCZOS)
    return icon


def draw(frame):
    rows = frame.replace("\ufe0f", "").splitlines()
    offset = 9 - len(rows)
    canvas = Image.new("RGB", (SIZE, SIZE), BACKGROUND)
    for y, row in enumerate(rows, offset):
        for x, symbol in enumerate(row, offset):
            icon = sprite(symbol)
            canvas.paste(icon, (40 + 54*x - icon.width//2, 68 + 47*y - icon.height//2), icon)
    return canvas


def frames():
    old = Image.new("RGB", (SIZE, SIZE), BACKGROUND)
    for tick, nxt, text in zip(TICKS, TICKS[1:] + (END,), FRAMES):
        new = draw(text)
        for i in range(nxt - tick):
            if tick == TICKS[0] and i < 6:
                # The grid opens from the lower right of the message bubble.
                shift = round(280 * (1-(i+1)/7)**2)
                scene = Image.new("RGB", new.size, BACKGROUND)
                scene.paste(new, (shift, shift))
            elif tick in SHRINK and i < 4:
                # Slide the remaining hearts into place, losing one row and column.
                ease = (1 - (i+1)/5)**2
                scene = Image.new("RGB", new.size, BACKGROUND)
                scene.paste(new, (-round(54*ease), -round(47*ease)))
            elif i == 0:
                scene = Image.blend(old, new, 0.62)
            else:
                scene = new
            yield scene
        old = new


def main():
    path = BASE / "assets" / "magic.mp4"
    path.parent.mkdir(exist_ok=True)
    with subprocess.Popen([
        "ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{SIZE}x{SIZE}", "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264",
        "-preset", "slow", "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(path),
    ], stdin=subprocess.PIPE) as encoder:
        for scene in frames():
            encoder.stdin.write(scene.tobytes())
    if encoder.returncode:
        raise SystemExit(encoder.returncode)


if __name__ == "__main__":
    main()
