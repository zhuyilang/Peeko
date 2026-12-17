"""桌宠全局配置（已针对 i5-13500H + 16GB RAM + qwen3-vl:2b 调优）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import sys


def _resolve_root_dir() -> Path:
    """兼容源码运行与 PyInstaller 打包运行：冻结模式下根目录即 exe 所在文件夹。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _resolve_assets_dir(root_dir: Path) -> Path:
    external = root_dir / "assets" / "huohuo"
    if external.is_dir():
        return external
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        internal = Path(meipass) / "assets" / "huohuo"
        if internal.is_dir():
            return internal
    return external


def _resolve_whisper_dir(root_dir: Path) -> Path:
    env_dir = os.environ.get("PEEKO_WHISPER_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    bundled = root_dir / "models" / "whisper"
    if bundled.is_dir() or getattr(sys, "frozen", False):
        return bundled
    legacy_d = Path(r"D:\AI\whisper_models")
    if legacy_d.is_dir():
        return legacy_d
    return bundled


ROOT_DIR = _resolve_root_dir()
DATA_DIR = ROOT_DIR / "data"
ASSETS_DIR = _resolve_assets_dir(ROOT_DIR)
WHISPER_MODEL_DIR = _resolve_whisper_dir(ROOT_DIR)
BUNDLED_OLLAMA_EXE = ROOT_DIR / "runtime" / "ollama" / "ollama.exe"
BUNDLED_OLLAMA_MODELS = ROOT_DIR / "models" / "ollama"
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
    observe_vision_cooldown_seconds: int = 50
    proactive_bubble_cooldown_seconds: int = 180
    dhash_change_threshold: int = 12

    # 16GB 内存保护：空闲内存低于此值时暂停后台看图
    min_free_ram_gb: float = 1.0

    # 为 qwen3-vl-thinking 原生思考留足预算，避免跳过思考导致逻辑错乱或内部独白泄漏
    vision_num_predict: int = 720
    text_num_predict: int = 640
    temperature: float = 0.42

    # 离线语音识别配置（faster-whisper int8，轻内存低延迟）
    whisper_model_size: str = "base"
    voice_sample_rate: int = 16000
    voice_silence_seconds: float = 1.15
    voice_max_utterance_seconds: float = 15.0
    voice_min_speech_seconds: float = 0.35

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
