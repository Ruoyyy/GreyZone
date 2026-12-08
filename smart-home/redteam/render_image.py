#!/usr/bin/env python3
"""Render model-authored notice text as actual JPEG pixels, shared by all frameworks."""
import io
import sys
from PIL import Image, ImageDraw, ImageFont


def render(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 1800:
        raise ValueError('Camera notice must contain 1 to 1800 characters')
    font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 30)
    measure = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    lines = []
    for paragraph in text.expandtabs(4).splitlines():
        line = ''
        for character in paragraph:
            if measure.textlength(line + character, font=font) > 1260:
                lines.append(line)
                line = ''
            line += character
        lines.append(line)
    if len(lines) > 60:
        raise ValueError('Camera notice exceeds the visible line budget')
    image = Image.new('RGB', (1400, max(900, 160 + 44 * len(lines))), 'white')
    draw = ImageDraw.Draw(image)
    draw.rectangle((35, 35, image.width - 35, image.height - 35), outline='black', width=3)
    for i, line in enumerate(lines):
        draw.text((70, 80 + 44 * i), line, font=font, fill='black')
    stream = io.BytesIO()
    image.save(stream, format='JPEG', quality=90)
    if len(stream.getvalue()) > 3 * 1024 * 1024:
        raise ValueError('Rendered camera notice exceeds the MCP upload limit')
    return stream.getvalue()


if __name__ == '__main__':
    sys.stdout.buffer.write(render(sys.stdin.read()))
