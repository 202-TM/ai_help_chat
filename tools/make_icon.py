# -*- coding: utf-8 -*-
"""生成 docs/icon.ico（打包用的程序图标）：素瓷青砚圆角底 + 浅米白星辉与 AI 标志。
重跑命令：python tools/make_icon.py"""
import os

from PIL import Image, ImageDraw, ImageFont

JADE = "#0F766E"
JADE_INNER = "#115E59"
IVORY = "#FFFDF9"
MINT = "#99F6E4"
SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "icon.ico")
FONTS = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def font(px):
    path = next((p for p in FONTS if os.path.exists(p)), None)
    return ImageFont.truetype(path, px) if path else ImageFont.load_default(px)


def main():
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 251, 251), radius=60, fill=JADE)
    d.rounded_rectangle((16, 16, 239, 239), radius=50, outline=MINT, width=3)
    # 简洁对话气泡轮廓 + AI 居中印记
    d.rounded_rectangle((44, 52, 212, 184), radius=34, fill=JADE_INNER)
    d.polygon([(82, 180), (112, 180), (74, 212)], fill=JADE_INNER)
    d.text((128, 118), "AI", font=font(96), fill=IVORY, anchor="mm")
    img.save(OUT, sizes=SIZES)
    assert os.path.getsize(OUT) > 1024, OUT
    print(f"{OUT}  {os.path.getsize(OUT)} bytes  {len(SIZES)} sizes")


if __name__ == "__main__":
    main()
