"""Draw a 450x600 mock of the remote's Now Playing screen (for renders only)."""

import sys

from PIL import Image, ImageDraw, ImageFont

W, H = 450, 600
AMBER = (244, 177, 62)
FONT = "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf"
FONT_R = "/usr/share/fonts/opentype/inter/Inter-Regular.otf"


def font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def main(out):
    im = Image.new("RGB", (W, H), (0, 0, 0))
    d = ImageDraw.Draw(im)
    # status line
    d.ellipse((22, 26, 34, 38), fill=(60, 200, 110))
    d.text((44, 20), "Apple TV · Projector", font=font(FONT_R, 19), fill=(160, 160, 160))
    d.rounded_rectangle((378, 24, 420, 40), 4, outline=(150, 150, 150), width=2)
    d.rectangle((382, 28, 408, 36), fill=(150, 150, 150))
    # artwork
    art = (95, 70, 355, 330)
    for i in range(art[3] - art[1]):
        t = i / (art[3] - art[1])
        c = (int(40 + 120 * t), int(25 + 60 * t), int(20 + 20 * t))
        d.line((art[0], art[1] + i, art[2], art[1] + i), fill=c)
    d.rounded_rectangle(art, 18, outline=(0, 0, 0), width=6)
    d.ellipse((175, 140, 275, 240), fill=(250, 200, 120))
    # title
    d.text((W // 2, 362), "Dune: Part Two", font=font(FONT, 32), fill=(240, 240, 240), anchor="mm")
    d.text((W // 2, 398), "Netflix", font=font(FONT_R, 21), fill=(150, 150, 150), anchor="mm")
    # progress
    d.rounded_rectangle((40, 440, 410, 448), 4, fill=(60, 60, 60))
    d.rounded_rectangle((40, 440, 190, 448), 4, fill=AMBER)
    d.ellipse((180, 434, 200, 454), fill=AMBER)
    d.text((40, 462), "1:04:12", font=font(FONT_R, 17), fill=(140, 140, 140))
    d.text((410, 462), "-1:42:09", font=font(FONT_R, 17), fill=(140, 140, 140), anchor="ra")
    # transport
    cy = 535
    d.ellipse((W // 2 - 42, cy - 42, W // 2 + 42, cy + 42), fill=(240, 240, 240))
    d.rectangle((W // 2 - 13, cy - 18, W // 2 - 5, cy + 18), fill=(0, 0, 0))
    d.rectangle((W // 2 + 5, cy - 18, W // 2 + 13, cy + 18), fill=(0, 0, 0))
    for sx in (-1, 1):
        x = W // 2 + sx * 120
        d.polygon([(x + sx * 14, cy), (x - sx * 6, cy - 14), (x - sx * 6, cy + 14)], fill=(220, 220, 220))
        d.polygon([(x + sx * 30, cy), (x + sx * 10, cy - 14), (x + sx * 10, cy + 14)], fill=(220, 220, 220))
    im.save(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "screen.png")
