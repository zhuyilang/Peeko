"""Ollama 本地千问视觉模型客户端，内置 <think> 截断防护与并发控制。"""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time
from typing import Optional

import httpx

from config import PetConfig
from persona import HUOHUO_PERSONA, parse_chat_reply, scrub_text, strip_stage_directions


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
    """严格清除闭合与未闭合的 <think> 思考段，绝不把内部独白直接展示给用户。"""
    cleaned = _THINK_TAG_RE.sub("", content or "")
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned).strip()
    if cleaned:
        return cleaned
    return ""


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

    for raw_line in text.splitlines():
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
        answer_prefix: str = "回复：",
    ) -> tuple[str, str, float]:
        # 在 </think> 后预填充答案起始前缀，强制模型直接进入正文而不再重新开启 <think>
        prefilled = list(messages) + [
            {"role": "assistant", "content": f"<think>\n</think>\n{answer_prefix}"}
        ]
        t0 = time.perf_counter()
        payload = {
            "model": self.config.model_name,
            "stream": False,
            "messages": prefilled,
            "options": {
                "temperature": temperature,
                "num_predict": num_predict,
                "repeat_penalty": 1.18,
                "stop": [
                    f"\n{self.config.pet_name}：",
                    f"{self.config.pet_name}：",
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

        # 极端兜底：如果仍被 <think> 吃空，换用简短开口预填充快速重试一次（避免长时间思考卡顿）
        if not _clean_response_text(content, thinking):
            retry_prefill = list(messages) + [
                {"role": "assistant", "content": "<think>\n</think>\n主人，"}
            ]
            retry_payload = {
                "model": self.config.model_name,
                "stream": False,
                "messages": retry_prefill,
                "options": {
                    "temperature": min(temperature, 0.4),
                    "num_predict": min(max(num_predict, 140), 220),
                },
            }
            resp2 = self._client.post("/api/chat", json=retry_payload)
            resp2.raise_for_status()
            msg2 = resp2.json().get("message", {})
            c2 = (msg2.get("content") or "").strip()
            content = f"主人，{c2}" if c2 and not c2.startswith("主人") else c2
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
                f"{HUOHUO_PERSONA}\n"
                f"你现在正蹲在主人电脑桌面上观察屏幕。当前前台软件：{safe_window}{extra_ctx}\n"
                f"请严格根据图片里真正看到的界面内容，按以下{line_count}行格式输出中文（不要猜没看到的内容，不要念.exe后缀）：\n"
                "摘要：<30字以内客观记录主人在看/做什么，尽量保留作品名、网页标题或界面主题>\n"
                "关键词：<3到5个中文关键词，用逗号分隔>\n"
                f"吐槽：<15到32字，以胆小可爱的藿藿口吻直接说一句自然搭话，禁止使用括号描写动作神态；如果画面很普通就写“无”>{app_type_line}"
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
                temperature=0.35,
                answer_prefix="摘要：",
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
            safe_window = scrub_text(window_hint, 140)
            safe_memory = scrub_text(memory_context, 420) if memory_context else "暂时还没有看屏记忆。"
            system_prompt = (
                f"{HUOHUO_PERSONA}\n"
                "直接用1~2句自然中文口语回复主人，只说直接说出口的话，绝对不要用括号描写动作、表情或神态，不要解释规则，不要念.exe后缀，没看到的内容别瞎编。\n"
                f"主人当前打开的软件：{safe_window}{unknown_hint}\n"
                f"你记得的事：{safe_memory}"
            )
            messages: list[dict] = [{"role": "system", "content": system_prompt}]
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
                answer_prefix="回复：",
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
