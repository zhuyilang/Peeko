"""后台屏幕观察线程与异步对话工作线程。"""

from __future__ import annotations

import os
import threading
import time
from typing import Optional

import psutil
from PySide6.QtCore import QThread, Signal

from app_classifier import resolve_app_info
from config import PetConfig
from memory_store import MemoryStore
from ollama_client import OllamaPetClient
from screen_probe import (
    ActiveWindowInfo,
    capture_screen_base64,
    get_active_window,
    hamming_distance,
)


class ScreenObserverWorker(QThread):
    """低频、资源友好的后台屏幕观察线程。"""

    state_changed = Signal(str)  # idle | watching | sleep
    status_text_changed = Signal(str)
    observation_saved = Signal(str, str, float)  # summary, comment, elapsed
    proactive_comment = Signal(str)

    def __init__(
        self,
        config: PetConfig,
        client: OllamaPetClient,
        memory: MemoryStore,
    ) -> None:
        super().__init__()
        self.config = config
        self.client = client
        self.memory = memory

        self._own_pid = os.getpid()
        self._stop_event = threading.Event()
        self._manual_event = threading.Event()
        self._auto_enabled = True
        self._sleeping = False

        self._last_dhash: Optional[int] = None
        self._last_window_key: str = ""
        self._last_bubble_window_key: str = ""
        self._last_vision_ts: float = 0.0
        self._last_bubble_ts: float = 0.0
        self._last_summary: str = ""
        self._last_external_window = ActiveWindowInfo(
            title="", process_name="", pid=0
        )

    @property
    def last_external_window(self) -> ActiveWindowInfo:
        return self._last_external_window

    def set_auto_enabled(self, enabled: bool) -> None:
        self._auto_enabled = enabled
        if not enabled:
            self.status_text_changed.emit("自动看屏已暂停（可随时手动让我看一眼）")
        else:
            self.status_text_changed.emit("自动看屏已开启（每45秒检测画面变化）")

    def set_sleeping(self, sleeping: bool) -> None:
        self._sleeping = sleeping
        if sleeping:
            self.state_changed.emit("sleep")
            self.status_text_changed.emit("休眠中，已暂停后台观察")
        else:
            self.state_changed.emit("idle")
            self.status_text_changed.emit("已唤醒，恢复轻度观察")

    def trigger_manual_observe(self) -> None:
        self._manual_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._manual_event.set()

    def _poll_window(self) -> ActiveWindowInfo:
        win = get_active_window()
        if win.pid and win.pid != self._own_pid:
            self._last_external_window = win
            return win
        return self._last_external_window

    def run(self) -> None:
        # 启动后先等 3 秒，再看用户是否开启自动观察
        while not self._stop_event.is_set():
            triggered_manually = self._manual_event.wait(
                timeout=self.config.observe_poll_seconds
            )
            if self._stop_event.is_set():
                break

            if triggered_manually:
                self._manual_event.clear()

            win = self._poll_window()

            if self._sleeping and not triggered_manually:
                continue

            if not self._auto_enabled and not triggered_manually:
                continue

            now = time.monotonic()
            if not triggered_manually:
                if now - self._last_vision_ts < self.config.observe_vision_cooldown_seconds:
                    continue

            # 16GB 内存保护：低内存时跳过后台自动看屏
            avail_gb = psutil.virtual_memory().available / (1024**3)
            if avail_gb < self.config.min_free_ram_gb and not triggered_manually:
                self.status_text_changed.emit(
                    f"空闲内存仅 {avail_gb:.2f}GB，已自动跳过看屏防卡顿"
                )
                continue

            try:
                image_b64, _, dhash = capture_screen_base64(
                    max_width=self.config.screen_max_width,
                    quality=self.config.screen_jpeg_quality,
                )
            except Exception as exc:
                self.status_text_changed.emit(f"截屏失败：{exc}")
                continue

            win_key = f"{win.process_name}|{win.title}"
            changed = (
                triggered_manually
                or self._last_dhash is None
                or win_key != self._last_window_key
                or hamming_distance(self._last_dhash, dhash)
                >= self.config.dhash_change_threshold
            )
            if not changed:
                continue

            app_info = resolve_app_info(win, self.memory)

            # 发起视觉推理（非阻塞抢锁：如果用户正在聊天则自动让位）
            self.state_changed.emit("watching")
            self.status_text_changed.emit(
                "正在偷看屏幕画面（纯 CPU 约需 20~30 秒）..."
            )
            try:
                result = self.client.analyze_screen(
                    image_b64=image_b64,
                    window_hint=app_info.to_prompt_line(),
                    last_summary=self._last_summary,
                    blocking=triggered_manually,
                    ask_app_type=app_info.is_unknown,
                )
            except Exception as exc:
                self.status_text_changed.emit(f"看屏推理出错：{exc}")
                self.state_changed.emit("sleep" if self._sleeping else "idle")
                continue

            if result is None:
                # 用户正在聊天，让位
                self.state_changed.emit("sleep" if self._sleeping else "idle")
                continue

            # 若原本是陌生软件且视觉模型识别出了有效类别，自动记入本地软件认识本
            if app_info.is_unknown and result.inferred_category and win.process_name:
                self.memory.upsert_app_profile(
                    process_name=win.process_name,
                    display_name=app_info.display_name,
                    category=result.inferred_category,
                    description=result.inferred_description,
                    source="vision",
                )

            self._last_dhash = dhash
            self._last_window_key = win_key
            self._last_vision_ts = time.monotonic()
            self._last_summary = result.summary

            self.memory.add_observation(
                process_name=app_info.display_name or win.process_name or "桌面",
                window_title=win.title or "",
                summary=result.summary,
                keywords=result.keywords,
                comment=result.comment,
                dhash=dhash,
            )

            self.state_changed.emit("sleep" if self._sleeping else "idle")
            self.status_text_changed.emit(
                f"刚记下：{result.summary[:24]} ({result.elapsed_seconds:.1f}s)"
            )
            self.observation_saved.emit(
                result.summary, result.comment, result.elapsed_seconds
            )

            if result.comment:
                now2 = time.monotonic()
                window_switched = win_key != self._last_bubble_window_key
                min_gap = (
                    self.config.proactive_bubble_cooldown_seconds
                    if window_switched
                    else max(300, self.config.proactive_bubble_cooldown_seconds * 2)
                )
                if triggered_manually or (now2 - self._last_bubble_ts >= min_gap):
                    self._last_bubble_ts = now2
                    self._last_bubble_window_key = win_key
                    self.proactive_comment.emit(result.comment)
            elif triggered_manually:
                self.proactive_comment.emit(f"我记住啦：{result.summary}")


class ChatWorker(QThread):
    """异步处理单次用户对话请求，避免阻塞桌宠界面动画。"""

    reply_ready = Signal(str, float, bool, str)  # content, elapsed, used_vision, mood
    error_occurred = Signal(str)

    def __init__(
        self,
        config: PetConfig,
        client: OllamaPetClient,
        memory: MemoryStore,
        user_text: str,
        external_window: ActiveWindowInfo,
        use_vision: bool,
    ) -> None:
        super().__init__()
        self.config = config
        self.client = client
        self.memory = memory
        self.user_text = user_text
        self.external_window = external_window
        self.use_vision = use_vision

    def run(self) -> None:
        try:
            # 1. 解析当前软件身份 & 检查用户是否在纠正软件用途/写入长期记忆
            app_info = resolve_app_info(self.external_window, self.memory)
            learned_app = self.memory.try_learn_app_correction(
                user_text=self.user_text,
                active_process=self.external_window.process_name,
                active_display_name=app_info.display_name,
            )
            if learned_app is not None:
                app_info = resolve_app_info(self.external_window, self.memory)

            fact = self.memory.try_extract_manual_fact(self.user_text)

            # 2. 按需截屏
            image_b64: Optional[str] = None
            if self.use_vision:
                image_b64, _, _ = capture_screen_base64(
                    max_width=self.config.screen_max_width,
                    quality=self.config.screen_jpeg_quality,
                )

            # 3. 检索相关记忆与最近聊天
            mem_ctx = self.memory.build_memory_context(
                query=self.user_text,
                current_process=app_info.display_name,
            )
            recent_records = self.memory.get_recent_chat(limit=6)
            recent_history = [
                {"role": r.role, "content": r.content} for r in recent_records
            ]

            self.memory.add_chat_message(
                "user", self.user_text, used_vision=self.use_vision
            )

            reply = self.client.chat(
                user_text=self.user_text,
                window_hint=app_info.to_prompt_line(),
                memory_context=mem_ctx,
                recent_history=recent_history,
                image_b64=image_b64,
                app_is_unknown=app_info.is_unknown,
            )
            final_text = reply.content
            if learned_app is not None:
                final_text = f"（已记住：{learned_app.display_name} = {learned_app.category}）{final_text}"
            elif fact:
                final_text = f"（已写入长期记忆本）{final_text}"

            self.memory.add_chat_message(
                "assistant", final_text, used_vision=reply.used_vision
            )
            self.reply_ready.emit(
                final_text, reply.elapsed_seconds, reply.used_vision, reply.mood
            )
        except Exception as exc:
            self.error_occurred.emit(str(exc))
