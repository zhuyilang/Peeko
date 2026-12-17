"""离线语音输入模块：支持「单次语音输入」与「持续聆听自动回复模式」（sounddevice + faster-whisper）。"""

from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import queue
import re
import threading
import time
from typing import Optional

import numpy as np
from PySide6.QtCore import QThread, Signal

from config import PetConfig, WHISPER_MODEL_DIR


# Whisper 在纯静音/环境噪点下偶发的常见字幕幻觉短语，直接过滤防止误回复
_HALLUCINATION_EXACT = {
    "谢谢观看",
    "谢谢收看",
    "感谢观看",
    "感谢收看",
    "字幕由",
    "请不吝点赞",
    "订阅",
    "谢谢",
    "嗯",
    "啊",
    "哦",
    "呃",
    "You",
    "Thank you.",
    "Thanks for watching.",
}
_HALLUCINATION_SUBSTRINGS = (
    "请不吝点赞",
    "点赞订阅",
    "打赏支持",
    "明镜与点点",
    "字幕组",
    "优优独播剧场",
    "中文字幕",
    "由Amara",
)


def _is_valid_transcript(text: str) -> bool:
    clean = re.sub(r"[\s，,。\.！!？?、~～]+", "", text or "")
    if len(clean) < 2:
        return False
    if text.strip() in _HALLUCINATION_EXACT or clean in _HALLUCINATION_EXACT:
        return False
    if any(bad in text for bad in _HALLUCINATION_SUBSTRINGS):
        return False
    return True


def _windows_safe_path(path: Path) -> str:
    """在 Windows 中文路径下优先尝试转为 8.3 短路径，避免部分原生 C++ 库打开含中文路径失败。"""
    raw = str(path.resolve())
    if os.name != "nt":
        return raw
    try:
        raw.encode("ascii")
        return raw
    except UnicodeEncodeError:
        pass
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        res = ctypes.windll.kernel32.GetShortPathNameW(raw, buf, len(buf))
        if res and res < len(buf) and buf.value:
            return buf.value
    except Exception:
        pass
    return raw


class LocalWhisperEngine:
    """懒加载本地 faster-whisper 识别引擎（int8 CPU，优先使用便携包内置离线模型）。"""

    def __init__(self, config: PetConfig, model_dir: Path = WHISPER_MODEL_DIR) -> None:
        self.config = config
        self.model_dir = model_dir
        self._model = None
        self._lock = threading.Lock()

    def ensure_loaded(self, status_cb=None) -> None:
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            self.model_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            if status_cb:
                status_cb(f"正在加载本地语音模型 ({self.config.whisper_model_size})...")
            from faster_whisper import WhisperModel

            local_bundle = self.model_dir / f"faster-whisper-{self.config.whisper_model_size}"
            if (local_bundle / "model.bin").exists():
                safe_bundle = _windows_safe_path(local_bundle)
                try:
                    self._model = WhisperModel(
                        safe_bundle,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=4,
                        local_files_only=True,
                    )
                except Exception:
                    # 若 8.3 短路径不可用且 C++ 层无法打开中文绝对路径，临时切入模型目录用 "." 加载
                    prev_cwd = os.getcwd()
                    try:
                        os.chdir(local_bundle)
                        self._model = WhisperModel(
                            ".",
                            device="cpu",
                            compute_type="int8",
                            cpu_threads=4,
                            local_files_only=True,
                        )
                    finally:
                        os.chdir(prev_cwd)
                return

            try:
                self._model = WhisperModel(
                    self.config.whisper_model_size,
                    device="cpu",
                    compute_type="int8",
                    download_root=str(self.model_dir),
                    cpu_threads=4,
                )
            except Exception:
                # 若直连 HuggingFace 失败，自动尝试国内镜像
                os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
                self._model = WhisperModel(
                    self.config.whisper_model_size,
                    device="cpu",
                    compute_type="int8",
                    download_root=str(self.model_dir),
                    cpu_threads=4,
                )

    def transcribe(self, audio_f32: np.ndarray, status_cb=None) -> str:
        self.ensure_loaded(status_cb=status_cb)
        if audio_f32.size < int(self.config.voice_sample_rate * 0.25):
            return ""
        with self._lock:
            segments, _ = self._model.transcribe(
                audio_f32,
                language="zh",
                beam_size=2,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 450},
                condition_on_previous_text=False,
                initial_prompt=(
                    "你好，藿藿，十王司，桂乃芬，素裳，寒鸦，雪衣，景元，绥园，令旗，符纸，看看屏幕。"
                ),
            )
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        text = "".join(parts).strip()
        return text if _is_valid_transcript(text) else ""


class VoiceInputManager(QThread):
    """统一管理「单次语音输入」与「持续聆听自动回复模式」的后台线程。"""

    transcript_ready = Signal(str)  # 识别出有效中文句
    status_changed = Signal(str)
    listening_active_changed = Signal(bool)  # 是否正在收音（用于界面脉冲灯）
    speech_level_changed = Signal(float)  # 0.0~1.0 实时麦克风音量
    mode_changed = Signal(str)  # idle | push_once | continuous
    error_occurred = Signal(str)

    def __init__(self, config: PetConfig, engine: Optional[LocalWhisperEngine] = None) -> None:
        super().__init__()
        self.config = config
        self.engine = engine or LocalWhisperEngine(config)

        self._stop_event = threading.Event()
        self._mode_lock = threading.Lock()
        self._mode: str = "idle"  # idle | push_once | continuous
        self._paused_for_reply: bool = False
        self._sleeping: bool = False
        self._finish_once_event = threading.Event()
        self._wake_event = threading.Event()

    @property
    def mode(self) -> str:
        with self._mode_lock:
            return self._mode

    def set_continuous_mode(self, enabled: bool) -> None:
        with self._mode_lock:
            self._mode = "continuous" if enabled else "idle"
            self._finish_once_event.clear()
        self._wake_event.set()
        self.mode_changed.emit(self.mode)

    def start_once(self) -> None:
        with self._mode_lock:
            self._mode = "push_once"
            self._finish_once_event.clear()
        self._wake_event.set()
        self.mode_changed.emit("push_once")

    def finish_once(self) -> None:
        """用户手动点停止录音时立即结束当前单次录制并开始转写。"""
        self._finish_once_event.set()

    def set_paused_for_reply(self, paused: bool) -> None:
        self._paused_for_reply = paused

    def set_sleeping(self, sleeping: bool) -> None:
        self._sleeping = sleeping
        self._wake_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._finish_once_event.set()
        self._wake_event.set()

    def run(self) -> None:
        import sounddevice as sd

        sr = self.config.voice_sample_rate
        block_ms = 30
        block_size = int(sr * block_ms / 1000)

        while not self._stop_event.is_set():
            cur_mode = self.mode
            if cur_mode == "idle" or (cur_mode == "continuous" and self._sleeping):
                self.listening_active_changed.emit(False)
                self.speech_level_changed.emit(0.0)
                self._wake_event.wait(timeout=0.5)
                self._wake_event.clear()
                continue

            # 首次进入语音模式时预加载本地 Whisper 模型
            try:
                self.engine.ensure_loaded(status_cb=self.status_changed.emit)
            except Exception as exc:
                self.error_occurred.emit(f"语音模型加载失败：{exc}")
                with self._mode_lock:
                    self._mode = "idle"
                self.mode_changed.emit("idle")
                continue

            audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)

            def _audio_cb(indata, frames, time_info, status) -> None:
                if self._stop_event.is_set():
                    return
                try:
                    audio_q.put_nowait(indata[:, 0].copy())
                except queue.Full:
                    pass

            try:
                stream = sd.InputStream(
                    samplerate=sr,
                    channels=1,
                    dtype="float32",
                    blocksize=block_size,
                    callback=_audio_cb,
                )
            except Exception as exc:
                self.error_occurred.emit(f"无法打开麦克风：{exc}")
                with self._mode_lock:
                    self._mode = "idle"
                self.mode_changed.emit("idle")
                continue

            with stream:
                self.listening_active_changed.emit(True)
                # 0.45 秒快速校准环境底噪
                noise_samples: list[float] = []
                calib_deadline = time.monotonic() + 0.45
                while time.monotonic() < calib_deadline and not self._stop_event.is_set():
                    try:
                        blk = audio_q.get(timeout=0.1)
                        rms = float(np.sqrt(np.mean(blk * blk) + 1e-12))
                        noise_samples.append(rms)
                    except queue.Empty:
                        pass

                noise_floor = float(np.median(noise_samples)) if noise_samples else 0.008
                speech_thresh = max(0.015, min(0.09, noise_floor * 2.8 + 0.006))

                if self.mode == "continuous":
                    self.status_changed.emit("持续聆听已开启，直接说话藿藿就会回应你")
                else:
                    self.status_changed.emit("正在听你说话（说完停顿或再点按钮结束）...")

                pre_roll: deque[np.ndarray] = deque(maxlen=12)  # ~360ms 预缓冲，防止吞首字
                utterance_chunks: list[np.ndarray] = []
                in_speech = False
                speech_start_ts = 0.0
                last_voice_ts = 0.0
                mode_start_ts = time.monotonic()
                level_emit_ts = 0.0

                while not self._stop_event.is_set():
                    active_mode = self.mode
                    if active_mode == "idle" or (active_mode == "continuous" and self._sleeping):
                        break

                    try:
                        blk = audio_q.get(timeout=0.08)
                    except queue.Empty:
                        if active_mode == "push_once" and self._finish_once_event.is_set():
                            break
                        continue

                    now = time.monotonic()
                    rms = float(np.sqrt(np.mean(blk * blk) + 1e-12))
                    if now - level_emit_ts >= 0.08:
                        level_emit_ts = now
                        norm_lvl = min(1.0, rms / max(speech_thresh * 3.0, 0.06))
                        self.speech_level_changed.emit(norm_lvl)

                    # 藿藿正在回复上一轮时暂不开启新句，避免堆积卡顿
                    if self._paused_for_reply and active_mode == "continuous":
                        in_speech = False
                        utterance_chunks.clear()
                        pre_roll.clear()
                        continue

                    is_voice = rms >= speech_thresh
                    if not in_speech:
                        pre_roll.append(blk)
                        # 平缓自适应底噪（避免环境变安静/略吵后阈值失效）
                        if rms < speech_thresh * 0.85:
                            noise_floor = noise_floor * 0.98 + rms * 0.02
                            speech_thresh = max(0.015, min(0.09, noise_floor * 2.8 + 0.006))
                        if is_voice:
                            in_speech = True
                            speech_start_ts = now
                            last_voice_ts = now
                            utterance_chunks = list(pre_roll)
                            self.status_changed.emit("正在收音聆听中...")
                        elif active_mode == "push_once":
                            if self._finish_once_event.is_set() or (now - mode_start_ts > 12.0):
                                self.status_changed.emit("没有听到声音哦，请再试一次")
                                with self._mode_lock:
                                    self._mode = "idle"
                                self.mode_changed.emit("idle")
                                break
                    else:
                        utterance_chunks.append(blk)
                        if is_voice:
                            last_voice_ts = now

                        silence_dur = now - last_voice_ts
                        total_dur = now - speech_start_ts
                        manual_done = active_mode == "push_once" and self._finish_once_event.is_set()

                        if (
                            manual_done
                            or silence_dur >= self.config.voice_silence_seconds
                            or total_dur >= self.config.voice_max_utterance_seconds
                        ):
                            audio_data = np.concatenate(utterance_chunks)
                            in_speech = False
                            utterance_chunks = []
                            pre_roll.clear()

                            if total_dur >= self.config.voice_min_speech_seconds or manual_done:
                                self.status_changed.emit("正在离线识别你说的话...")
                                try:
                                    text = self.engine.transcribe(audio_data)
                                except Exception as exc:
                                    self.error_occurred.emit(f"语音识别失败：{exc}")
                                    text = ""

                                if text:
                                    self.transcript_ready.emit(text)
                                elif active_mode == "push_once":
                                    self.status_changed.emit("没听清，可以再说一遍吗？")
                                else:
                                    self.status_changed.emit("持续聆听中，直接说话就行")

                            if active_mode == "push_once":
                                self._finish_once_event.clear()
                                with self._mode_lock:
                                    self._mode = "idle"
                                self.mode_changed.emit("idle")
                                break

            self.listening_active_changed.emit(False)
            self.speech_level_changed.emit(0.0)
