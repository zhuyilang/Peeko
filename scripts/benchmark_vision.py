r"""千问本地视觉模型算力与理解效果压测脚本。

用法：
  1) 合成测试图基准测试（默认，不截取你的真实桌面）：
     .\.venv\Scripts\python.exe scripts\benchmark_vision.py
  2) 真实桌面截屏实测：
     .\.venv\Scripts\python.exe scripts\benchmark_vision.py --live
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time

import httpx
from PIL import Image, ImageDraw, ImageFont
import psutil

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from screen_probe import (  # noqa: E402
    capture_screen_base64,
    get_active_window,
    image_to_jpeg_base64,
)

OLLAMA_BASE_URL = "http://127.0.0.1:11434"


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ):
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def build_synthetic_screenshot(width: int = 960, height: int = 540) -> Image.Image:
    """生成一张模拟 B站/视频播放器 界面的测试图，用于安全压测。"""
    img = Image.new("RGB", (width, height), (24, 26, 32))
    draw = ImageDraw.Draw(img)

    # 顶部标题栏
    draw.rectangle([0, 0, width, 44], fill=(38, 41, 50))
    font_sm = _load_cjk_font(18)
    font_md = _load_cjk_font(24)
    font_lg = _load_cjk_font(32)
    draw.text((16, 10), "哔哩哔哩 - 【深度解析】为什么主角在第三集突然黑化？", fill=(235, 238, 245), font=font_sm)

    # 视频播放画面区域（模拟夜晚城市与角色剪影 + 字幕）
    draw.rectangle([24, 60, width - 24, height - 70], fill=(16, 28, 52), outline=(70, 90, 120), width=2)
    # 模拟月亮和高楼剪影
    draw.ellipse([740, 90, 820, 170], fill=(245, 230, 160))
    for i, h in enumerate([160, 220, 140, 260, 190, 230, 150]):
        x0 = 50 + i * 120
        draw.rectangle([x0, height - 70 - h, x0 + 95, height - 70], fill=(28, 36, 56))
    # 模拟底部字幕
    draw.rectangle([170, height - 135, width - 170, height - 88], fill=(0, 0, 0))
    draw.text((220, height - 126), "台词：其实这一切从三年前就已经注定了。", fill=(255, 255, 255), font=font_md)

    # 底部进度条与弹幕标签
    draw.rectangle([24, height - 54, width - 24, height - 46], fill=(60, 65, 80))
    draw.rectangle([24, height - 54, 420, height - 46], fill=(251, 114, 153))
    draw.text((24, height - 38), "12:34 / 24:10    弹幕：前方高能！ / 终于破案了", fill=(190, 200, 215), font=font_sm)
    draw.text((60, 90), "EP.03 夜幕降临", fill=(160, 200, 255), font=font_lg)
    return img


def build_synthetic_game_screenshot(width: int = 960, height: int = 540) -> Image.Image:
    """生成第二张不同场景的模拟测试图（避免热推理命中同一张图 KV 缓存）。"""
    img = Image.new("RGB", (width, height), (20, 30, 24))
    draw = ImageDraw.Draw(img)
    font_sm = _load_cjk_font(18)
    font_md = _load_cjk_font(24)

    draw.rectangle([0, 0, width, 40], fill=(35, 45, 38))
    draw.text((16, 8), "冒险者传说 - 第五章 遗迹Boss战", fill=(230, 245, 230), font=font_sm)

    # 血条与状态栏
    draw.rectangle([40, 65, 340, 90], fill=(60, 20, 20), outline=(200, 200, 200))
    draw.rectangle([42, 67, 115, 88], fill=(220, 50, 50))
    draw.text((40, 98), "HP: 24%  警告：生命值过低！", fill=(255, 120, 120), font=font_sm)

    # Boss 血条
    draw.rectangle([280, 440, 760, 465], fill=(50, 20, 60), outline=(220, 180, 255))
    draw.rectangle([282, 442, 620, 463], fill=(180, 60, 220))
    draw.text((380, 410), "暗影守护者 LV.45", fill=(235, 200, 255), font=font_md)
    return img


def get_ollama_ps(client: httpx.Client) -> list[dict]:
    try:
        resp = client.get(f"{OLLAMA_BASE_URL}/api/ps", timeout=5.0)
        resp.raise_for_status()
        return resp.json().get("models", [])
    except Exception:
        return []


def run_once(
    client: httpx.Client,
    model: str,
    image_b64: str,
    window_hint: str,
    label: str,
) -> None:
    prompt = (
        "你是一只陪伴用户的可爱桌面宠物。请根据这张电脑屏幕截图"
        f"（当前前台窗口：{window_hint}），"
        "用1~2句自然口语概括：用户正在看/做什么，以及画面最值得吐槽或关心的点。"
    )
    payload = {
        "model": model,
        "stream": False,
        "messages": [
            {
                "role": "user",
                "content": prompt,
                "images": [image_b64],
            },
            {
                "role": "assistant",
                "content": "<think>\n\n</think>\n",
            },
        ],
        "options": {
            "temperature": 0.4,
            "num_predict": 160,
        },
    }

    mem_before_gb = psutil.virtual_memory().available / (1024**3)
    t0 = time.perf_counter()
    resp = client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload, timeout=180.0)
    elapsed = time.perf_counter() - t0
    resp.raise_for_status()
    data = resp.json()
    mem_after_gb = psutil.virtual_memory().available / (1024**3)

    msg = data.get("message", {})
    content = (msg.get("content") or "").strip()
    thinking = (msg.get("thinking") or "").strip()

    load_s = data.get("load_duration", 0) / 1e9
    prompt_eval_s = data.get("prompt_eval_duration", 0) / 1e9
    eval_s = data.get("eval_duration", 0) / 1e9
    eval_cnt = data.get("eval_count", 0)
    prompt_cnt = data.get("prompt_eval_count", 0)
    tps = (eval_cnt / eval_s) if eval_s > 0 else 0.0

    print(f"\n=== [{label}] ===")
    print(f"端到端总耗时 : {elapsed:.2f} s  (其中模型加载: {load_s:.2f} s)")
    print(f"看图+提示词  : {prompt_cnt} tokens, 耗时 {prompt_eval_s:.2f} s")
    print(f"生成回复     : {eval_cnt} tokens, 耗时 {eval_s:.2f} s ({tps:.1f} tok/s)")
    print(f"系统可用内存 : {mem_before_gb:.2f} GB -> {mem_after_gb:.2f} GB")
    if thinking:
        print(f"模型思考(节选): {thinking[:120]}{'...' if len(thinking) > 120 else ''}")
    print(f"桌宠回复     : {content}")


def main() -> None:
    parser = argparse.ArgumentParser(description="千问视觉模型桌面感知测速")
    parser.add_argument("--model", default="qwen3-vl:2b", help="Ollama 模型名")
    parser.add_argument("--live", action="store_true", help="截取真实屏幕测试")
    parser.add_argument("--width", type=int, default=960, help="缩放最大宽度")
    args = parser.parse_args()

    with httpx.Client(trust_env=False) as client:
        if args.live:
            win = get_active_window()
            window_hint = f"{win.process_name or '未知进程'} | {win.title or '无标题'}"
            image_b64, size, _ = capture_screen_base64(max_width=args.width, quality=80)
            print(f"模式: 真实截屏 | 尺寸: {size[0]}x{size[1]} | 窗口: {window_hint}")
        else:
            img = build_synthetic_screenshot(width=args.width, height=int(args.width * 9 / 16))
            image_b64 = image_to_jpeg_base64(img, quality=80)
            window_hint = "chrome.exe | 哔哩哔哩 - 【深度解析】"
            print(f"模式: 合成测试图 | 尺寸: {img.width}x{img.height} | 大小: {len(image_b64) * 3 // 4 // 1024} KB")

            run_once(client, args.model, image_b64, window_hint, "第1次(视频画面)")

            img2 = build_synthetic_game_screenshot(width=args.width, height=int(args.width * 9 / 16))
            image_b64_2 = image_to_jpeg_base64(img2, quality=80)
            window_hint_2 = "game.exe | 冒险者传说"
            run_once(client, args.model, image_b64_2, window_hint_2, "第2次(热模型看全新游戏画面)")
            ps_models = get_ollama_ps(client)
            print("\n=== Ollama 运行状态 (/api/ps) ===")
            if not ps_models:
                print("未检测到常驻加载的模型。")
            for m in ps_models:
                total_gb = m.get("size", 0) / (1024**3)
                vram_gb = m.get("size_vram", 0) / (1024**3)
                print(
                    f"模型: {m.get('name')} | 总占用: {total_gb:.2f} GB | "
                    f"显存/Vulkan(size_vram): {vram_gb:.2f} GB | 上下文: {m.get('context_length')}"
                )
            return

        run_once(client, args.model, image_b64, window_hint, "第1次(含冷启动加载)")
        run_once(client, args.model, image_b64, window_hint, "第2次(热推理基准)")

        ps_models = get_ollama_ps(client)
        print("\n=== Ollama 运行状态 (/api/ps) ===")
        if not ps_models:
            print("未检测到常驻加载的模型。")
        for m in ps_models:
            total_gb = m.get("size", 0) / (1024**3)
            vram_gb = m.get("size_vram", 0) / (1024**3)
            print(
                f"模型: {m.get('name')} | 总占用: {total_gb:.2f} GB | "
                f"显存/Vulkan(size_vram): {vram_gb:.2f} GB | 上下文: {m.get('context_length')}"
            )


if __name__ == "__main__":
    main()
