# -*- coding: utf-8 -*-
"""根据 docs/app-icon.png 生成全平台（Windows ICO / PC UI / Web / Android Adaptive）应用图标。
可选 --source <原图> 自动去除右下角水印并刷新 docs/app-icon.png。
重跑命令：python tools/make_icon.py
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER = os.path.join(ROOT, "docs", "app-icon.png")
ICO_OUT = os.path.join(ROOT, "docs", "icon.ico")
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def clean_watermark(src_path: str) -> Image.Image:
    im = Image.open(src_path).convert("RGB")
    arr = np.array(im)
    h, w, _ = arr.shape
    y0 = int(round(h * 0.915))
    x0 = int(round(w * 0.70))
    ref_l = int(round(w * 0.58))
    ref_r = int(round(w * 0.68))
    for y in range(y0, h):
        ref_color = np.median(arr[y, ref_l:ref_r], axis=0).astype(np.uint8)
        arr[y, x0:] = ref_color
    return Image.fromarray(arr, "RGB")


def extract_emblem(clean_rgb: Image.Image):
    arr = np.array(clean_rgb)
    h, w, _ = arr.shape
    paper_rgb = tuple(int(v) for v in np.median(arr[20:60, 20:60].reshape(-1, 3), axis=0))
    bg = np.array(paper_rgb, dtype=np.float32)
    dist = np.linalg.norm(arr.astype(np.float32) - bg, axis=2)
    ys, xs = np.where(dist > 18)
    cx = int(round((xs.min() + xs.max()) / 2.0))
    cy = int(round((ys.min() + ys.max()) / 2.0))
    rad = int(round(max(xs.max() - xs.min(), ys.max() - ys.min()) / 2.0)) + 2

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=255)
    rgba = clean_rgb.convert("RGBA")
    rgba.putalpha(mask)
    pad = max(8, int(round(rad * 0.02)))
    box = (max(0, cx - rad - pad), max(0, cy - rad - pad), min(w, cx + rad + pad), min(h, cy + rad + pad))
    return rgba.crop(box), paper_rgb


def build_all(source_path: str | None = None):
    if source_path:
        clean_rgb = clean_watermark(source_path)
        os.makedirs(os.path.dirname(MASTER), exist_ok=True)
        clean_rgb.resize((1024, 1024), Image.Resampling.LANCZOS).save(MASTER, optimize=True)
        print(f"Master updated (watermark removed): {MASTER}")
    else:
        clean_rgb = Image.open(MASTER).convert("RGB")

    emblem_rgba, paper_rgb = extract_emblem(clean_rgb)
    paper_hex = "#{:02X}{:02X}{:02X}".format(*paper_rgb)

    for rel, sz in (
        (os.path.join("app", "assets", "app-icon.png"), 256),
        (os.path.join("mobile", "android", "app", "src", "main", "assets", "logo.png"), 192),
        (os.path.join("services", "qq_chat_archive", "static", "icon.png"), 192),
    ):
        out = os.path.join(ROOT, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        emblem_rgba.resize((sz, sz), Image.Resampling.LANCZOS).save(out, optimize=True)
        print(f"Saved {rel} ({sz}x{sz})")

    ico_base = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    ico_emblem = emblem_rgba.resize((496, 496), Image.Resampling.LANCZOS)
    ico_base.alpha_composite(ico_emblem, (8, 8))
    ico_base.save(ICO_OUT, sizes=ICO_SIZES)
    assert os.path.getsize(ICO_OUT) > 1024, ICO_OUT
    print(f"Saved {ICO_OUT} ({os.path.getsize(ICO_OUT)} bytes, {len(ICO_SIZES)} sizes)")

    res_dir = os.path.join(ROOT, "mobile", "android", "app", "src", "main", "res")
    densities = {
        "mdpi": (48, 108),
        "hdpi": (72, 162),
        "xhdpi": (96, 216),
        "xxhdpi": (144, 324),
        "xxxhdpi": (192, 432),
    }
    for dpi, (legacy_sz, fg_sz) in densities.items():
        mdir = os.path.join(res_dir, f"mipmap-{dpi}")
        os.makedirs(mdir, exist_ok=True)
        fg = Image.new("RGBA", (fg_sz, fg_sz), (0, 0, 0, 0))
        inner_sz = int(round(fg_sz * 0.64))
        inner = emblem_rgba.resize((inner_sz, inner_sz), Image.Resampling.LANCZOS)
        off = (fg_sz - inner_sz) // 2
        fg.alpha_composite(inner, (off, off))
        fg.save(os.path.join(mdir, "ic_launcher_foreground.png"), optimize=True)

        sq = Image.new("RGBA", (legacy_sz, legacy_sz), paper_rgb + (255,))
        sq_inner_sz = int(round(legacy_sz * 0.86))
        sq_inner = emblem_rgba.resize((sq_inner_sz, sq_inner_sz), Image.Resampling.LANCZOS)
        sq_off = (legacy_sz - sq_inner_sz) // 2
        sq.alpha_composite(sq_inner, (sq_off, sq_off))
        sq.save(os.path.join(mdir, "ic_launcher.png"), optimize=True)

        rnd = Image.new("RGBA", (legacy_sz, legacy_sz), (0, 0, 0, 0))
        rmask = Image.new("L", (legacy_sz, legacy_sz), 0)
        ImageDraw.Draw(rmask).ellipse((0, 0, legacy_sz - 1, legacy_sz - 1), fill=255)
        rnd.paste(sq, (0, 0), rmask)
        rnd.save(os.path.join(mdir, "ic_launcher_round.png"), optimize=True)

    anydpi = os.path.join(res_dir, "mipmap-anydpi-v26")
    values = os.path.join(res_dir, "values")
    os.makedirs(anydpi, exist_ok=True)
    os.makedirs(values, exist_ok=True)
    adaptive_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@color/ic_launcher_background" />\n'
        '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
        '</adaptive-icon>\n'
    )
    for name in ("ic_launcher.xml", "ic_launcher_round.xml"):
        with open(os.path.join(anydpi, name), "w", encoding="utf-8") as f:
            f.write(adaptive_xml)
    with open(os.path.join(values, "ic_launcher_background.xml"), "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            f'    <color name="ic_launcher_background">{paper_hex}</color>\n'
            "</resources>\n"
        )
    print(f"Android adaptive icons + mipmaps generated (bg={paper_hex})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=None, help="Optional raw image path (strips bottom-right watermark)")
    args = parser.parse_args()
    build_all(args.source)


if __name__ == "__main__":
    main()
