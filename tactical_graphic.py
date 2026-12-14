"""Prepare the optional program graphic outside the encoder/overlay feeder threads."""
from functools import lru_cache
from io import BytesIO
import zlib

from browser_overlay import WIDTH, HEIGHT, rgba_png

LEFT, TOP = 1520, 800
STRIDE = WIDTH*4 + 1  # PNG filter byte followed by one RGBA scanline


@lru_cache(maxsize=1)
def _prepare(png):
    # The upper 800 rows never change between scoreboard updates. Keep the
    # compressor state at this boundary, then fork it for each new mini-pitch.
    from PIL import Image
    with Image.open(BytesIO(png)) as image:
        if image.size != (WIDTH, HEIGHT):
            raise ValueError('Unexpected graphic size')
        # Preserve the original compositor's zero RGB under fully transparent pixels.
        base = Image.alpha_composite(Image.new('RGBA', image.size), image.convert('RGBA'))
    raw = memoryview(base.tobytes())
    rows = bytearray(HEIGHT*STRIDE)
    for i in range(HEIGHT):
        rows[i*STRIDE+1:(i+1)*STRIDE] = raw[i*(STRIDE-1):(i+1)*(STRIDE-1)]
    encoder = zlib.compressobj(1)
    prefix = encoder.compress(memoryview(rows)[:TOP*STRIDE])
    return prefix, encoder, rows[TOP*STRIDE:], base.crop((LEFT, TOP, LEFT+332, TOP+220))


def compose(png, sample):
    from PIL import Image, ImageDraw

    prefix, encoder, bottom, scoreboard = _prepare(png)
    field = Image.new('RGBA', (332, 220), (0, 0, 0, 0))
    draw = ImageDraw.Draw(field)
    draw.rounded_rectangle((0, 0, 331, 219), 16, fill='#081924e0')
    draw.rectangle((12, 12, 320, 208), fill='#165749', outline='white', width=2)
    draw.line((166, 12, 166, 208), 'white', 2)
    draw.ellipse((140, 84, 192, 136), outline='white', width=2)
    for left in (12, 272):
        draw.rectangle((left, 52, left+48, 168), outline='white', width=2)
    for p in sample['players'] + ([sample['ball']] if sample['ball'] else []):
        x, y = p['xy']
        x = round(166 + x*308/sample['pitch']['length'])
        y = round(110 + y*196/sample['pitch']['width'])
        ball = 'id' not in p
        r = 5 if ball else 7
        colour = 'white' if ball else sample['kits'].get(p['team'], '#9daab3')
        draw.ellipse((x-r, y-r, x+r, y+r), colour, '#07101b', 2)
    # Score67 has priority anywhere the operator's graphic overlaps the pitch.
    field.alpha_composite(scoreboard)
    raw = memoryview(field.tobytes())
    rows = bottom.copy()
    width = field.width*4
    for i in range(field.height):
        start = i*STRIDE + 1 + LEFT*4
        rows[start:start+width] = raw[i*width:(i+1)*width]
    stream = encoder.copy()
    return rgba_png(prefix + stream.compress(rows) + stream.flush())
