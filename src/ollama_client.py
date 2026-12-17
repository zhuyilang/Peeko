"""Ollama 本地千问视觉模型客户端，内置 <think> 截断防护与并发控制。"""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time
from typing import Optional

import httpx

from config import PetConfig
from lore_rag import FEW_SHOT_EXAMPLES, retrieve_lore
from persona import (
    HUOHUO_PERSONA,
    is_sane_screen_comment,
    parse_chat_reply,
    scrub_text,
    strip_stage_directions,
)


_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL)


@dataclass(frozen=True)
class ScreenAnalysis:
    summary: str
    keywords: str
    comment: str
    elapsed_seconds: float
    raw_content: str
    inferred_category: str = ""
    inferred_description: str = ""


@dataclass(frozen=True)
class ChatReply:
    content: str
    elapsed_seconds: float
    used_vision: bool
    mood: str = "idle"
    thinking_preview: str = ""


def _clean_response_text(content: str, thinking: str = "") -> str:
    """严格清除闭合、未闭合以及孤立的 <think>/</think> 标记，绝不把内部独白展示给用户。"""
    cleaned = _THINK_TAG_RE.sub("", content or "")
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    if "</think>" in cleaned:
        # 若模型在正文中意外输出了孤立 </think>，取其前面已成句的正文（若为空则取后面）
        before, after = cleaned.split("</think>", 1)
        cleaned = before.strip() or after.strip()
    cleaned = cleaned.replace("</think>", "").strip()
    return cleaned


_VALID_CATEGORIES = (
    "开发工具",
    "AI工具",
    "浏览器",
    "视频播放",
    "音乐播放",
    "办公学习",
    "聊天社交",
    "创作工具",
    "游戏",
    "系统工具",
    "其他",
)


def _parse_screen_analysis(text: str, elapsed: float) -> ScreenAnalysis:
    summary = ""
    keywords = ""
    comment = ""
    inferred_category = ""
    inferred_description = ""

    # 兼容模型把「摘要：…关键词：…吐槽：…」挤在同一行的情况，先按字段前缀强制换行
    normalized = re.sub(
        r"(?<!\n)\s*((?:摘要|总结|画面|内容|关键词|标签|吐槽|搭话|评论|回复|软件类型|应用类型|软件类别)\s*[:：])",
        r"\n\1",
        text or "",
    )

    for raw_line in normalized.splitlines():
        line = raw_line.strip().lstrip("-*• ")
        if not line:
            continue
        m_sum = re.match(r"^(?:摘要|总结|画面|内容)\s*[:：]\s*(.+)$", line)
        if m_sum and not summary:
            summary = m_sum.group(1).strip()
            continue
        m_kw = re.match(r"^(?:关键词|标签)\s*[:：]\s*(.+)$", line)
        if m_kw and not keywords:
            keywords = m_kw.group(1).strip()
            continue
        m_cmt = re.match(r"^(?:吐槽|搭话|评论|回复)\s*[:：]\s*(.+)$", line)
        if m_cmt and not comment:
            comment = m_cmt.group(1).strip()
            continue
        m_app = re.match(r"^(?:软件类型|应用类型|软件类别)\s*[:：]\s*(.+)$", line)
        if m_app and not inferred_category:
            val = m_app.group(1).strip()
            parts = re.split(r"[|｜\-—：:，,]", val, maxsplit=1)
            raw_cat = parts[0].strip()
            for valid in _VALID_CATEGORIES:
                if valid in raw_cat:
                    inferred_category = valid
                    break
            if not inferred_category and raw_cat and raw_cat not in {"未知", "不确定", "无"}:
                inferred_category = raw_cat[:12]
            if len(parts) > 1:
                inferred_description = parts[1].strip()[:30]
            continue

    if not summary:
        flat = " ".join(ln.strip() for ln in text.splitlines() if ln.strip())
        summary = flat[:80] if flat else "屏幕画面记录"
    if comment in {"无", "无。", "暂无", "None", "-"}:
        comment = ""
    elif comment:
        comment = strip_stage_directions(comment)
        if not is_sane_screen_comment(comment, summary):
            comment = ""

    return ScreenAnalysis(
        summary=summary,
        keywords=keywords,
        comment=comment,
        elapsed_seconds=elapsed,
        raw_content=text,
        inferred_category=inferred_category,
        inferred_description=inferred_description,
    )


class OllamaPetClient:
    """封装与本地 Ollama 的通信，提供互斥锁确保用户聊天优先于后台看屏。"""

    def __init__(self, config: PetConfig) -> None:
        self.config = config
        self.inference_lock = threading.Lock()
        # 本地 Ollama 必须禁用系统代理(trust_env=False)，避免开代理时访问 127.0.0.1 报 502
        self._client = httpx.Client(
            base_url=config.ollama_base_url, timeout=180.0, trust_env=False
        )

    def close(self) -> None:
        self._client.close()

    def health_check(self) -> tuple[bool, str]:
        try:
            resp = self._client.get("/api/tags", timeout=4.0)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            if any(self.config.model_name in m for m in models):
                return True, f"已连接本地模型 {self.config.model_name}"
            return False, f"Ollama 已启动，但未找到模型 {self.config.model_name}"
        except Exception as exc:
            return False, f"无法连接 Ollama ({self.config.ollama_base_url}): {exc}"

    def _chat_request(
        self,
        messages: list[dict],
        num_predict: int,
        temperature: float,
        fallback_prefix: str = "嗯，",
        single_line_fallback: bool = True,
    ) -> tuple[str, str, float]:
        # 使用 qwen3-vl:2b 原生思考模式：Ollama 会把内部思考隔离到 message.thinking，
        # 只在 message.content 返回经过思考、逻辑连贯且不泄漏 CoT 的最终正文。
        t0 = time.perf_counter()
        payload = {
            "model": self.config.model_name,
            "stream": False,
            "messages": list(messages),
            "options": {
                "temperature": temperature,
                "num_predict": num_predict,
                "repeat_penalty": 1.12,
                "stop": [
                    f"\n{self.config.pet_name}：",
                    "\n用户：",
                    "\n主人：",
                ],
            },
        }
        resp = self._client.post("/api/chat", json=payload)
        resp.raise_for_status()
        msg = resp.json().get("message", {})
        content = (msg.get("content") or "").strip()
        thinking = (msg.get("thinking") or "").strip()

        # 极端兜底：仅当极少数情况下思考耗尽 num_predict 导致 content 为空时，
        # 用严格单行截止的短预填充补救一次，确保绝不卡空也不泄漏多行思考过程。
        if not _clean_response_text(content, thinking):
            stop_tokens = ["</think>", "<think>", "\n用户：", "\n主人："]
            if single_line_fallback:
                stop_tokens.insert(0, "\n")
            retry_prefill = list(messages) + [
                {"role": "assistant", "content": f"<think>\n</think>\n{fallback_prefix}"}
            ]
            retry_payload = {
                "model": self.config.model_name,
                "stream": False,
                "messages": retry_prefill,
                "options": {
                    "temperature": min(temperature, 0.35),
                    "num_predict": 140,
                    "repeat_penalty": 1.15,
                    "stop": stop_tokens,
                },
            }
            resp2 = self._client.post("/api/chat", json=retry_payload)
            resp2.raise_for_status()
            msg2 = resp2.json().get("message", {})
            c2 = (msg2.get("content") or "").strip()
            content = f"{fallback_prefix}{c2}" if c2 and not c2.startswith(fallback_prefix) else c2
            thinking = (msg2.get("thinking") or "").strip()

        elapsed = time.perf_counter() - t0
        return content, thinking, elapsed

    def analyze_screen(
        self,
        image_b64: str,
        window_hint: str,
        last_summary: str = "",
        blocking: bool = False,
        ask_app_type: bool = False,
    ) -> Optional[ScreenAnalysis]:
        """分析一张屏幕截图并提取结构化记忆。blocking=False 时若用户正在聊天则直接跳过。"""
        acquired = self.inference_lock.acquire(blocking=blocking)
        if not acquired:
            return None
        try:
            extra_ctx = f"\n上一次看到的画面是：{scrub_text(last_summary, 90)}" if last_summary else ""
            safe_window = scrub_text(window_hint, 140)
            app_type_line = (
                "\n软件类型：<根据真实界面判断，从[开发工具/AI工具/浏览器/视频播放/音乐播放/办公学习/聊天社交/创作工具/游戏/系统工具/其他]选一个>|<10字内说明这个软件的用途；若界面看不清写“未知”>"
                if ask_app_type
                else ""
            )
            line_count = "4" if ask_app_type else "3"
            prompt = (
                "你是温柔礼貌的桌面宠物「藿藿」，正在观察主人的电脑屏幕。\n"
                f"当前前台软件：{safe_window}{extra_ctx}\n"
                f"请先极简确认图片里真实看到的内容（思考控制在2句话内），再严格分{line_count}行输出中文（必须符合常识和逻辑，不要瞎编，不要念.exe）：\n"
                "摘要：<30字以内客观记录主人在看/做什么，保留作品名、网页或工具主题>\n"
                "关键词：<3到5个中文关键词，用逗号分隔>\n"
                f"吐槽：<针对画面具体内容说一句温柔自然、符合逻辑的12~24字关心或感叹；禁止括号动作描写，禁止强行提怕鬼/怕黑/辞职信/尾巴；若只是普通代码、聊天或和上次差不多，直接写“无”>{app_type_line}"
            )
            messages = [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [image_b64],
                }
            ]
            content, thinking, elapsed = self._chat_request(
                messages=messages,
                num_predict=self.config.vision_num_predict,
                temperature=0.3,
                fallback_prefix="摘要：",
                single_line_fallback=False,
            )
            cleaned = _clean_response_text(content, thinking)
            if cleaned and not cleaned.startswith(("摘要", "总结")):
                cleaned = f"摘要：{cleaned}"
            return _parse_screen_analysis(cleaned, elapsed)
        finally:
            self.inference_lock.release()

    def chat(
        self,
        user_text: str,
        window_hint: str,
        memory_context: str,
        recent_history: list[dict[str, str]],
        image_b64: Optional[str] = None,
        app_is_unknown: bool = False,
    ) -> ChatReply:
        """与用户对话。默认纯文本秒回，附带 image_b64 时结合实时截屏回答。"""
        with self.inference_lock:
            unknown_hint = (
                "（注意：这个软件你还不认识，千万别猜它是游戏，顺口怯生生问主人它是干嘛用的就行）"
                if app_is_unknown and not image_b64
                else ""
            )
            safe_window = scrub_text(window_hint, 120)
            safe_memory = scrub_text(memory_context, 360) if memory_context else ""
            lore_hits = retrieve_lore(user_text, safe_window if image_b64 else "", max_items=2)
            # 仅当带图、未命中个人闲聊词条、或主人主动提到电脑/屏幕/记忆/工作时才带入前台窗口与看屏记忆，
            # 避免 2B 模型在聊个人爱好/角色话题时被英文窗口标题带偏
            screen_related = bool(image_b64) or any(
                kw in user_text
                for kw in (
                    "屏幕", "电脑", "软件", "窗口", "程序", "网页", "视频", "代码",
                    "工作", "学习", "刚才", "之前", "记得", "记住", "在看", "在玩",
                    "这个", "那是", "看下", "看看", "帮我",
                )
            )
            context_parts: list[str] = []
            if lore_hits:
                context_parts.append(f"相关角色记忆（自然融入回答，不要生硬背诵）：\n{lore_hits}")
            if screen_related or not lore_hits:
                if safe_window:
                    context_parts.append(
                        f"主人电脑前台参考（仅在话题相关时提及，绝不要把主人在用的软件说成你在做）：{safe_window}{unknown_hint}"
                    )
                if safe_memory:
                    context_parts.append(f"你记得的事：{safe_memory}")
            context_block = ("\n" + "\n".join(context_parts)) if context_parts else ""
            system_prompt = (
                f"{HUOHUO_PERSONA}\n"
                "内部思考请尽量简短（1~2句话想完立刻回复）。\n"
                "最终回复只输出1~2句自然中文口语，绝对不要用括号描写动作、表情或神态，不要解释规则，不要照念英文窗口标题或.exe后缀，没看到的内容别瞎编。"
                f"{context_block}"
            )
            messages: list[dict] = [{"role": "system", "content": system_prompt}]
            # 注入 Few-Shot 示范对话，零训练即可让 2B 模型稳定保持纯藿藿语气
            messages.extend(FEW_SHOT_EXAMPLES)
            for turn in recent_history[-6:]:
                messages.append(
                    {"role": turn["role"], "content": turn["content"]}
                )

            user_msg: dict = {"role": "user", "content": user_text}
            if image_b64:
                user_msg["images"] = [image_b64]
            messages.append(user_msg)

            content, thinking, elapsed = self._chat_request(
                messages=messages,
                num_predict=(
                    self.config.vision_num_predict
                    if image_b64
                    else self.config.text_num_predict
                ),
                temperature=self.config.temperature,
                fallback_prefix="嗯，",
                single_line_fallback=True,
            )
            cleaned = _clean_response_text(content, thinking)
            parsed_text, mood = parse_chat_reply(cleaned, pet_name=self.config.pet_name)
            if not parsed_text:
                parsed_text = "呜……刚才一紧张脑袋空白了，能再跟我说一次吗？"
                mood = "scared"
            return ChatReply(
                content=parsed_text,
                elapsed_seconds=elapsed,
                used_vision=bool(image_b64),
                mood=mood or "happy",
                thinking_preview=thinking[:160],
            )
