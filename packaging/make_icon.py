"""Generate packaging/icon.ico: dark rounded square with mint-to-amber sound bars."""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 256
BG = (11, 14, 20, 255)  # #0b0e14
MINT = (61, 220, 151)  # #3ddc97
AMBER = (242, 180, 92)  # #f2b45c
BARS = [0.35, 0.62, 0.95, 0.70, 0.45]


def lerp(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3)) + (255,)


def main() -> None:
    out = Path(__file__).with_name("icon.ico")
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = SIZE * 0.04
    draw.rounded_rectangle(
        [margin, margin, SIZE - margin, SIZE - margin],
        radius=SIZE * 0.22,
        fill=BG,
    )
    center_y = SIZE / 2
    bar_width = SIZE * 0.09
    gap = SIZE * 0.055
    total = len(BARS) * bar_width + (len(BARS) - 1) * gap
    x = (SIZE - total) / 2
    for index, height in enumerate(BARS):
        color = lerp(MINT, AMBER, index / (len(BARS) - 1))
        half = SIZE * 0.30 * height
        draw.rounded_rectangle(
            [x, center_y - half, x + bar_width, center_y + half],
            radius=bar_width / 2,
            fill=color,
        )
        x += bar_width + gap
    image.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
