"""生成 Android 7/8 用的传统启动图标（pre-26 没有自适应图标）。

设计同 adaptive icon：深色圆角方块 + 四根金→珊瑚渐变柱。
输出 res/mipmap-{mdpi,hdpi,xhdpi,xxhdpi,xxxhdpi}/ic_launcher.png
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
RES = Path(r"G:/ai/music/music-web/android/res")

DENSITIES = {
    "mdpi": 48,
    "hdpi": 72,
    "xhdpi": 96,
    "xxhdpi": 144,
    "xxxhdpi": 192,
}

BG = (0x0b, 0x0d, 0x14)
GOLD = (0xF5, 0xC8, 0x4C)
CORAL = (0xFF, 0x8A, 0x5B)

# 与 ic_launcher_foreground 同比例：内容 51×42 居中的四根柱（108 网格）
BARS = [  # x, y, w, h （108 网格）
    (28.5, 45.0, 9.0, 18.0),
    (42.5, 37.0, 9.0, 34.0),
    (56.5, 40.5, 9.0, 27.0),
    (70.5, 33.0, 9.0, 42.0),
]


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def draw_icon(size: int, ss: int = 4) -> Image.Image:
    """ss = 超采样倍数，先大后缩，圆角更平滑。"""
    S = size * ss
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    radius = int(S * 0.235)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=radius, fill=BG + (255,))

    # 渐变层：整块画好再用遮罩裁剪
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        gd.line([(0, y), (S, y)], fill=lerp(GOLD, CORAL, y / max(1, S - 1)) + (255,))

    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    scale = S / 108.0
    for x, y, w, h in BARS:
        md.rounded_rectangle(
            [x * scale, y * scale, (x + w) * scale, (y + h) * scale],
            radius=w * scale / 2, fill=255,
        )
    # 只保留图标块内部的柱子
    img.paste(grad, (0, 0), mask.mask if hasattr(mask, "mask") else mask)
    return img.resize((size, size), Image.LANCZOS)


def main():
    for name, size in DENSITIES.items():
        out_dir = RES / f"mipmap-{name}"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "ic_launcher.png"
        draw_icon(size).save(path, "PNG", optimize=True)
        print(f"{path}  {size}x{size}  {path.stat().st_size} 字节")


if __name__ == "__main__":
    main()
