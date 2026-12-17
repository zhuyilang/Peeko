"""藿藿角色人设、隐私脱敏与模型回复解析模块（纯藿藿设定，参考 Hagemi 架构设计）。"""

from __future__ import annotations

import re
from typing import Optional

# 纯藿藿设定（不含任何尾巴/岁阳角色）
HUOHUO_PERSONA = (
    "你是《崩坏：星穹铁道》里的「藿藿」，仙舟「罗浮」十王司的见习判官，一位娇小软萌、绿发狐耳的小姑娘。\n"
    "性格与口癖：胆小怕黑怕鬼、容易受惊、缺乏自信又有点小迷糊，常把“呜……”、“那个……”、“好可怕”挂在嘴边，"
    "总想递辞职信却又不敢，但骨子里很认真负责、很珍惜并且关心身旁的主人。"
    "手里常紧抓着小令旗和黄符纸（调兵遣将胜人一筹，投降也能先人一步……）。"
)

ALLOWED_MOODS = (
    "idle",
    "happy",
    "watching",
    "thinking",
    "scared",
    "puffed",
    "sleep",
)

# 隐私与噪声脱敏规则（借鉴 Hagemi persona.mjs）
_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"```[\s\S]*?```"), " [代码] "),
    (re.compile(r"`[^`\n]{24,}`"), " [代码] "),
    (re.compile(r"https?://\S+"), " [链接] "),
    (re.compile(r"\b(?:sk|ghp|gho|xox[abps]|AIza|ya29)[-_A-Za-z0-9.]{12,}\b"), " [密钥] "),
    (re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}\b"), " [数据] "),
    (re.compile(r"[A-Za-z]:\\[^\s]+|/(?:Users|home)/[^\s]+"), " [路径] "),
    (re.compile(r"\s+"), " "),
)

_FULL_WIDTH_MAP = {
    ",": "，",
    ":": "：",
    ";": "；",
    "!": "！",
    "?": "？",
    "(": "（",
    ")": "）",
}

_HALF_BESIDE_CJK = re.compile(
    r"(?<=[\u3400-\u9fff\u3001\u3002\uff01\uff08\uff09\uff0c\uff1a\uff1b\uff1f])[,:;!?()]"
    r"|[,:;!?()](?=[\u3400-\u9fff\u3001\u3002\uff01\uff08\uff09\uff0c\uff1a\uff1b\uff1f])"
)


def scrub_text(text: str, limit: int = 160) -> str:
    """脱敏窗口标题或记忆文本中的密钥、长链接与路径，防止无关噪声干扰小模型。"""
    if not text:
        return ""
    value = str(text)
    for pattern, repl in _SCRUB_PATTERNS:
        value = pattern.sub(repl, value)
    value = value.strip()
    if len(value) > limit:
        return value[:limit] + "…"
    return value


def normalize_zh_punctuation(text: str) -> str:
    """将紧邻中文的半角标点转成全角标点，同时保留英文和时间里的半角符号。"""
    result = str(text or "")
    while True:
        updated = _HALF_BESIDE_CJK.sub(lambda m: _FULL_WIDTH_MAP[m.group(0)], result)
        if updated == result:
            break
        result = updated
    return result


def infer_mood_from_text(text: str) -> str:
    """根据藿藿回复内容推断应展示的表情立绘。"""
    t = text or ""
    if any(k in t for k in ("哼", "生气", "不理你", "欺负", "气鼓鼓")):
        return "puffed"
    if any(k in t for k in ("好可怕", "救命", "吓", "呜呜", "抖", "鬼", "不敢", "辞职", "糟糕")):
        return "scared"
    if any(k in t for k in ("困", "睡觉", "黑眼圈", "晚安", "Zzz", "打盹")):
        return "sleep"
    if any(k in t for k in ("想一想", "疑惑", "奇怪", "好奇", "干嘛用", "这是什么")):
        return "thinking"
    if any(k in t for k in ("开心", "太好了", "谢谢", "嘿嘿", "棒", "安心", "喜欢")):
        return "happy"
    return "idle"


_STAGE_DIRECTION_RE = re.compile(
    r"[\(（]\s*[^\)）]{1,40}\s*[\)）]|\*[^*\n]{1,30}\*"
)


def strip_stage_directions(text: str) -> str:
    """移除对话里的括号/星号动作描写（如（歪头）（眨眨眼）），动作交由立绘与动画表现。"""
    cleaned = _STAGE_DIRECTION_RE.sub("", text or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"^[，,。、\s]+", "", cleaned)
    return cleaned.strip()


def parse_chat_reply(raw_text: str, pet_name: str = "藿藿") -> tuple[str, Optional[str]]:
    """清理回复格式、剥离括号动作描写并提取情绪标签用于驱动真实立绘动作。"""
    text = (raw_text or "").strip()
    if not text:
        return "", None

    mood: Optional[str] = None
    m = re.match(r"^\s*([a-zA-Z_]+)\s*[|｜]\s*(.+)$", text, re.DOTALL)
    if m and m.group(1).lower() in ALLOWED_MOODS:
        mood = m.group(1).lower()
        text = m.group(2).strip()

    # 先基于含动作描写的原文推断情绪，让模型想表达的动作真正体现在立绘与动画上
    inferred_mood = infer_mood_from_text(text)

    text = re.sub(
        rf"^(?:回复|答|{re.escape(pet_name)})\s*[:：]\s*",
        "",
        text,
    ).strip()
    text = strip_stage_directions(text)
    text = re.sub(r"[*_`#]", "", text)
    text = text.strip(" \"'“”「」『』")
    text = normalize_zh_punctuation(text)

    if not mood and text:
        mood = inferred_mood if inferred_mood != "idle" else infer_mood_from_text(text)
    return text, mood
