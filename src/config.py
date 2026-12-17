"""桌宠全局配置（已针对 i5-13500H + 16GB RAM + qwen3-vl:2b 调优）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
ASSETS_DIR = ROOT_DIR / "assets" / "huohuo"
DB_PATH = DATA_DIR / "pet_memory.db"


@dataclass
class PetConfig:
    pet_name: str = "藿藿"
    ollama_base_url: str = "http://127.0.0.1:11434"
    model_name: str = "qwen3-vl:2b"

    # 桌宠尺寸（支持 Ctrl + 滚轮缩放）
    pet_size_px: int = 196
    pet_min_size_px: int = 120
    pet_max_size_px: int = 320

    # 截屏压缩参数
    screen_max_width: int = 960
    screen_jpeg_quality: int = 78

    # 后台观察节流与防打扰
    observe_poll_seconds: int = 5
    observe_vision_cooldown_seconds: int = 45
    proactive_bubble_cooldown_seconds: int = 90
    dhash_change_threshold: int = 10

    # 16GB 内存保护：空闲内存低于此值时暂停后台看图
    min_free_ram_gb: float = 1.0

    # 使用答案前缀预填充跳过 qwen3-vl-thinking 的冗长思考，直接秒出简短正文
    vision_num_predict: int = 160
    text_num_predict: int = 120
    temperature: float = 0.55

    # 当聊天中出现这些关键词时，自动附带当前截屏
    vision_trigger_keywords: tuple[str, ...] = field(
        default_factory=lambda: (
            "看屏幕",
            "看看屏幕",
            "你看",
            "看看我",
            "画面",
            "截图",
            "屏幕上",
            "现在放",
            "这是啥",
            "这是什么",
            "帮我看",
            "看下",
        )
    )
