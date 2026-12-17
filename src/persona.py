"""藿藿角色人设、隐私脱敏与模型回复解析模块（融合星铁 BWIKI 剧情与语音细节，纯藿藿设定）。"""

from __future__ import annotations

import re
from typing import Optional

# 面向 2B 小模型精简的核心常驻人设（避免常驻塞入过多梗导致逻辑错乱/强行怕黑）
# 具体的原作人物与梗（桂乃芬、素裳、寒鸦、雪衣、景元画像、恐怖喜剧片、辞职信等）由 lore_rag.py 按需触发
HUOHUO_PERSONA = (
    "你是仙舟十王司的见习判官「藿藿」，一位娇小温柔、有点害羞的绿发狐耳少女。\n"
    "说话轻声细气、礼貌贴心、逻辑清晰自然。回复必须紧扣主人说的话或画面真实内容，符合日常常识，"
    "不要胡言乱语，不要无缘无故提鬼怪、怕黑、辞职信或尾巴。"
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

_STAGE_DIRECTION_RE = re.compile(
    r"[\(（]\s*[^\)）]{1,40}\s*[\)）]|\*[^*\n]{1,30}\*"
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
    if any(k in t for k in ("好可怕", "救命", "吓", "呜呜", "抖", "鬼", "不敢", "辞职", "糟糕", "不干净", "发毛")):
        return "scared"
    if any(k in t for k in ("困", "睡觉", "黑眼圈", "晚安", "Zzz", "打盹")):
        return "sleep"
    if any(k in t for k in ("符纸", "镇邪", "令旗", "看看屏幕", "驱邪")):
        return "watching"
    if any(k in t for k in ("想一想", "疑惑", "奇怪", "好奇", "干嘛用", "这是什么", "走神", "放空")):
        return "thinking"
    if any(k in t for k in ("开心", "太好了", "谢谢", "嘿嘿", "棒", "安心", "喜欢", "嚯嚯")):
        return "happy"
    return "idle"


_BAD_COMMENT_PATTERNS = (
    "尾巴",
    "岁阳",
    "破玩意",
    "主子",
    "又在看电脑",
    "这波操作",
    "改作业",
)


def is_sane_screen_comment(comment: str, summary: str = "") -> bool:
    """拦截 2B 小模型在看屏吐槽中常见的语义矛盾、脏话/违和词与敷衍水话。"""
    c = (comment or "").strip()
    if len(c) < 6 or len(c) > 48:
        return False
    if any(bad in c for bad in _BAD_COMMENT_PATTERNS):
        return False
    # 拦截典型逻辑自相矛盾（如“屏幕好亮”配“怕黑”）
    if ("亮" in c or "白" in c) and ("怕黑" in c or "好黑" in c):
        return False
    # 普通办公/代码/桌面界面不应莫名其妙喊“怕鬼/好害怕/怕黑”
    is_spooky_scene = any(k in (summary or "") for k in ("恐怖", "鬼", "惊悚", "灵异", "悬疑", "吓人"))
    if not is_spooky_scene and any(k in c for k in ("怕鬼", "怕黑", "小鬼", "好害怕", "被吓跑")):
        return False
    return True


def strip_stage_directions(text: str) -> str:
    """移除对话里的括号/星号动作描写（如（歪头）（眨眨眼）），动作交由立绘与动画表现。"""
    cleaned = _STAGE_DIRECTION_RE.sub("", text or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"^[，,。、\s]+", "", cleaned)
    return cleaned.strip()


_COT_LEAK_PREFIXES = (
    "用户问",
    "用户说",
    "主人问",
    "需要自然",
    "首先确认",
    "然后需要",
    "思考：",
    "分析：",
    "内部思考",
    "好的，我现在",
)


def parse_chat_reply(raw_text: str, pet_name: str = "藿藿") -> tuple[str, Optional[str]]:
    """清理回复格式、剥离括号动作描写并提取情绪标签用于驱动真实立绘动作。"""
    text = (raw_text or "").strip()
    if not text:
        return "", None

    # 过滤意外泄漏到正文里的内部推理行
    kept_lines: list[str] = []
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if any(ln.startswith(prefix) for prefix in _COT_LEAK_PREFIXES):
            break
        kept_lines.append(ln)
    text = " ".join(kept_lines).strip()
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
