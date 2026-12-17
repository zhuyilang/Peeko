"""将纯白底 Q 版藿藿立绘无损抠图为高精 1024x1024 透明底 PNG，增强细节清晰度并底部居中对齐。"""

from __future__ import annotations

from collections import deque
from pathlib import Path
import sys

from PIL import Image, ImageEnhance, ImageFilter


def remove_white_bg_floodfill(
    img: Image.Image,
    white_thresh: int = 236,
    sat_thresh: int = 26,
    soft_thresh: int = 205,
) -> Image.Image:
    """从四周边界洪泛抠除纯白背景，完整保留角色内部的白色衣袖、符纸与眼中高光。"""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    pix = rgba.load()

    def is_bg_pixel(r: int, g: int, b: int) -> bool:
        mx = max(r, g, b)
        mn = min(r, g, b)
        return mn >= white_thresh and (mx - mn) <= sat_thresh

    visited = bytearray(w * h)
    bg_mask = bytearray(w * h)
    q: deque[tuple[int, int]] = deque()

    for x in range(w):
        for y in (0, h - 1):
            r, g, b, _ = pix[x, y]
            if is_bg_pixel(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, _ = pix[x, y]
            if is_bg_pixel(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))

    while q:
        cx, cy = q.popleft()
        bg_mask[cy * w + cx] = 1
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if not visited[nidx]:
                    r, g, b, _ = pix[nx, ny]
                    if is_bg_pixel(r, g, b):
                        visited[nidx] = 1
                        q.append((nx, ny))

    for y in range(h):
        row_off = y * w
        for x in range(w):
            if bg_mask[row_off + x]:
                pix[x, y] = (0, 0, 0, 0)

    edge_updates: list[tuple[int, int, tuple[int, int, int, int]]] = []
    for y in range(1, h - 1):
        row_off = y * w
        for x in range(1, w - 1):
            if bg_mask[row_off + x]:
                continue
            has_bg_neighbor = (
                bg_mask[row_off + x - 1]
                or bg_mask[row_off + x + 1]
                or bg_mask[(y - 1) * w + x]
                or bg_mask[(y + 1) * w + x]
            )
            if not has_bg_neighbor:
                continue
            r, g, b, a = pix[x, y]
            mx = max(r, g, b)
            mn = min(r, g, b)
            if mn >= soft_thresh and (mx - mn) <= 34:
                ratio = max(0.0, min(1.0, (255 - mn) / max(1, 255 - soft_thresh)))
                new_a = int(a * ratio * 0.85)
                if new_a < 18:
                    edge_updates.append((x, y, (0, 0, 0, 0)))
                else:
                    edge_updates.append((x, y, (int(r * 0.86), int(g * 0.86), int(b * 0.86), new_a)))

    for x, y, val in edge_updates:
        pix[x, y] = val

    return rgba


def enhance_sprite_crispness(rgba: Image.Image) -> Image.Image:
    """仅对 RGB 通道做适度锐化与微对比增强，让线稿、符纸纹路与瞳孔高光更清晰锐利。"""
    r, g, b, a = rgba.split()
    rgb = Image.merge("RGB", (r, g, b))
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.1, percent=85, threshold=2))
    rgb = ImageEnhance.Contrast(rgb).enhance(1.05)
    r2, g2, b2 = rgb.split()
    return Image.merge("RGBA", (r2, g2, b2, a))


def normalize_sprite(
    rgba: Image.Image,
    canvas_size: int = 1024,
    content_ratio: float = 0.88,
) -> Image.Image:
    """保留 1024px 高清细节，裁掉多余透明边距并底部居中对齐。"""
    alpha = rgba.getchannel("A")
    bbox = alpha.getbbox()
    if not bbox:
        return Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))

    cropped = rgba.crop(bbox)
    cw, ch = cropped.size
    max_dim = int(canvas_size * content_ratio)
    scale = min(max_dim / cw, max_dim / ch)
    nw = max(1, int(round(cw * scale)))
    nh = max(1, int(round(ch * scale)))
    resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)
    resized = enhance_sprite_crispness(resized)

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    offset_x = (canvas_size - nw) // 2
    bottom_pad = int(canvas_size * 0.05)
    offset_y = max(0, canvas_size - nh - bottom_pad)
    canvas.paste(resized, (offset_x, offset_y), resized)
    return canvas


def process_all(raw_dir: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    sources = sorted(
        p for p in raw_dir.iterdir() if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    for src in sources:
        img = Image.open(src)
        cut = remove_white_bg_floodfill(img)
        norm = normalize_sprite(cut, canvas_size=1024, content_ratio=0.88)
        dst = out_dir / f"{src.stem}.png"
        norm.save(dst, format="PNG", optimize=True)
        outputs.append(dst)
        print(f"[CUTOUT-HD] {src.name} -> {dst} ({norm.size[0]}x{norm.size[1]})")
    return outputs


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    raw = root / "assets" / "huohuo" / "raw"
    out = root / "assets" / "huohuo"
    if not raw.exists():
        print(f"未找到原始图目录: {raw}", file=sys.stderr)
        sys.exit(1)
    process_all(raw, out)
