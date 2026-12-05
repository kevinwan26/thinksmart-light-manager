"""Draw the app mark and export standard desktop icon sizes."""

from math import cos, radians, sin
from pathlib import Path
import struct
import sys

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
scale = 4
surface = Image.new("RGBA", (128 * scale, 128 * scale))
draw = ImageDraw.Draw(surface)


def box(*coords):
    return tuple(round(coord * scale) for coord in coords)


draw.rounded_rectangle(box(4, 4, 124, 124), radius=24 * scale, fill="#142A4D")
draw.ellipse(box(55, 20, 73, 38), fill="#F2BE73")
ring = (30, 47, 98, 110)
for start, end, fill in ((-75, 75, "#E5F1FF"), (105, 255, "#6CC6FF")):
    draw.arc(box(*ring), start, end, fill=fill, width=11 * scale)
    for angle in (start, end):
        x = 64 + 28.5 * cos(radians(angle))
        y = 78.5 + 26 * sin(radians(angle))
        draw.ellipse(box(x - 5.5, y - 5.5, x + 5.5, y + 5.5), fill=fill)
draw.ellipse(box(56, 70, 72, 86), fill="#F4F8FE")

logo = surface.resize((128, 128), Image.Resampling.LANCZOS)
logo.save(root / "app/logo.png")
logo.save(root / "app/logo.ico", sizes=[(n, n) for n in (16, 20, 24, 32, 48, 64, 128)])


def record(kind, number, payload=b"", flags=0):
    head = struct.pack("<HHHHIHHII", 0xFFFF, kind, 0xFFFF, number, 0, flags, 0, 0, 0)
    return struct.pack("<II", len(payload), len(head) + 8) + head + payload + bytes(-len(payload) % 4)


ico = (root / "app/logo.ico").read_bytes()
_, _, count = struct.unpack_from("<HHH", ico)
resources = record(0, 0)
group = ico[:6]
for index in range(count):
    start = 6 + 16 * index
    size, offset = struct.unpack_from("<II", ico, start + 8)
    resources += record(3, index + 1, ico[offset:offset + size], 0x1030)
    group += ico[start:start + 12] + struct.pack("<H", index + 1)
resources += record(14, 1, group, 0x1030)
resources += record(24, 1, (root / "windows/launcher.manifest").read_bytes(), 0x1030)
Path(sys.argv[1]).write_bytes(resources)
