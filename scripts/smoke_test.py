"""端到端自检脚本：验证记忆库、PySide6 渲染、以及千问 qwen3-vl:2b 真实视觉+记忆对话闭环。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmark_vision import build_synthetic_screenshot  # noqa: E402
from config import PetConfig  # noqa: E402
from memory_store import MemoryStore  # noqa: E402
from ollama_client import OllamaPetClient  # noqa: E402
from screen_probe import image_to_jpeg_base64  # noqa: E402


def test_qt_ui_offscreen() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from config import ASSETS_DIR
    from pet_ui import ChatMemoryDialog, SpeechBubble, SpriteLibrary

    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        mem = MemoryStore(Path(tmp) / "ui_test.db")
        cfg = PetConfig()
        sprites = SpriteLibrary(ASSETS_DIR)
        icon = sprites.tray_icon()
        assert not icon.isNull(), "托盘图标绘制失败"
        bubble = SpeechBubble()
        bubble._label.setText("测试气泡")
        bubble.adjustSize()
        dlg = ChatMemoryDialog(cfg, mem, sprites)
        dlg.set_status("自检状态")
        dlg.refresh_memory_lists()
        dlg.close()
        bubble.close()
    print(f"[OK] PySide6 界面组件离屏初始化与绘制验证通过 (已加载立绘: {len(sprites._originals)} 套)")


def test_memory_and_ollama_e2e() -> None:
    cfg = PetConfig()
    client = OllamaPetClient(cfg)
    try:
        ok, msg = client.health_check()
        print(f"[INFO] Ollama 健康检查: {ok} - {msg}")
        assert ok, msg

        with tempfile.TemporaryDirectory() as tmp:
            mem = MemoryStore(Path(tmp) / "e2e_test.db")
            fact = mem.try_extract_manual_fact("记住我最喜欢看悬疑推理动漫")
            assert fact is not None, "长期记忆抽取失败"

            # 1) 真实测试视觉屏幕理解 + 3行结构化解析
            img = build_synthetic_screenshot(960, 540)
            b64 = image_to_jpeg_base64(img, quality=78)
            analysis = client.analyze_screen(
                image_b64=b64,
                window_hint="chrome.exe | 哔哩哔哩 - 【深度解析】为什么主角在第三集突然黑化？",
                blocking=True,
            )
            assert analysis is not None
            print(
                f"[OK] 看屏分析 ({analysis.elapsed_seconds:.1f}s)\n"
                f"     摘要  : {analysis.summary}\n"
                f"     关键词: {analysis.keywords}\n"
                f"     吐槽  : {analysis.comment}"
            )
            assert analysis.summary, "屏幕摘要为空"

            mem.add_observation(
                process_name="chrome.exe",
                window_title="哔哩哔哩 - 【深度解析】为什么主角在第三集突然黑化？",
                summary=analysis.summary,
                keywords=analysis.keywords,
                comment=analysis.comment,
            )

            # 2) 真实测试纯文本 + 记忆检索快聊
            ctx = mem.build_memory_context(
                query="我刚才在B站看什么视频呀？记得我喜欢什么类型吗？",
                current_process="chrome.exe",
            )
            reply = client.chat(
                user_text="我刚才在B站看什么视频呀？记得我喜欢什么类型吗？",
                window_hint="chrome.exe | 哔哩哔哩",
                memory_context=ctx,
                recent_history=[],
                image_b64=None,
            )
            print(
                f"[OK] 记忆快聊 ({reply.elapsed_seconds:.1f}s)\n"
                f"     桌宠回复: {reply.content}"
            )
            assert reply.content, "桌宠回复为空"
    finally:
        client.close()


if __name__ == "__main__":
    test_qt_ui_offscreen()
    test_memory_and_ollama_e2e()
    print("\nALL SMOKE TESTS PASSED!")
