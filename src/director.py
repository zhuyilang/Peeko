"""纯逻辑行为导演与互动情绪状态机（纯藿藿设定，参考 Hagemi director.mjs）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import random
import time
from typing import Optional


def time_of_day(now: Optional[datetime] = None) -> str:
    dt = now or datetime.now()
    hour = dt.hour
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 14:
        return "noon"
    if 14 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    if 2 <= hour < 5:
        return "dawn"
    return "night"


def is_late_night(now: Optional[datetime] = None) -> bool:
    hour = (now or datetime.now()).hour
    return 1 <= hour < 5


@dataclass(frozen=True)
class TouchReaction:
    event: str  # pet | poke | scared | puffed | coax | shaken | grab | ward_charm | daydream | flag_practice | resign_doodle
    pose: str
    duration_ms: int
    gesture: str = ""  # hop | recoil | pop | wobble | tilt
    particle: str = ""  # hearts | sparkles | sweat | steam | talisman


class TouchMoodDirector:
    """管理摸头安抚、连续戳刺气鼓鼓、摇晃头晕以及定时关怀的纯状态机。"""

    def __init__(self) -> None:
        self.annoyance: float = 0.0
        self.puffed_until: float = 0.0
        self.last_pet_bubble_ts: float = 0.0
        self.last_interact_ts: float = time.monotonic()

        # 摇晃检测
        self._shake_flips: int = 0
        self._shake_sign: int = 0
        self._shake_clock: float = 0.0

        # 摸头摩擦累计
        self._rub_dist: float = 0.0
        self._last_rub_x: float = 0.0
        self._last_rub_y: float = 0.0
        self._last_rub_ts: float = 0.0

        # 久坐与熬夜关怀冷却 + 原作待机小剧场节拍
        self._session_start_ts: float = time.monotonic()
        self._last_late_notice_ts: float = 0.0
        self._last_long_notice_ts: float = 0.0
        self._next_vignette_ts: float = time.monotonic() + random.uniform(45.0, 80.0)

    @property
    def is_puffed(self) -> bool:
        return time.monotonic() < self.puffed_until

    def decay_mood(self, dt: float) -> None:
        if self.annoyance > 0 and not self.is_puffed:
            self.annoyance = max(0.0, self.annoyance - dt * 0.12)

    def on_pat_head(self, now: Optional[float] = None) -> Optional[TouchReaction]:
        ts = now if now is not None else time.monotonic()
        self.last_interact_ts = ts
        if ts < self.puffed_until:
            self.puffed_until = 0.0
            self.annoyance = 0.0
            self.last_pet_bubble_ts = ts
            return TouchReaction(
                event="coax",
                pose="happy",
                duration_ms=3200,
                gesture="hop",
                particle="hearts",
            )
        self.annoyance = max(0.0, self.annoyance - 1.8)
        if ts - self.last_pet_bubble_ts < 2.2:
            return None
        self.last_pet_bubble_ts = ts
        return TouchReaction(
            event="pet",
            pose="happy",
            duration_ms=2600,
            gesture="pop",
            particle="hearts",
        )

    def on_rub_head(self, x: float, y: float, now: Optional[float] = None) -> Optional[TouchReaction]:
        ts = now if now is not None else time.monotonic()
        if ts - self._last_rub_ts > 0.45:
            self._rub_dist = 0.0
        else:
            self._rub_dist += math.hypot(x - self._last_rub_x, y - self._last_rub_y)
        self._last_rub_x = x
        self._last_rub_y = y
        self._last_rub_ts = ts
        if self._rub_dist >= 220.0:
            self._rub_dist = 90.0
            return self.on_pat_head(ts)
        return None

    def on_poke(self, in_head: bool, now: Optional[float] = None) -> Optional[TouchReaction]:
        ts = now if now is not None else time.monotonic()
        if in_head:
            return self.on_pat_head(ts)
        self.last_interact_ts = ts
        if ts < self.puffed_until:
            return TouchReaction(
                event="puffed",
                pose="puffed",
                duration_ms=3000,
                gesture="pop",
                particle="steam",
            )
        self.annoyance += 1.0
        if self.annoyance >= 5.0:
            self.puffed_until = ts + 12.0
            return TouchReaction(
                event="puffed",
                pose="puffed",
                duration_ms=12000,
                gesture="pop",
                particle="steam",
            )
        if self.annoyance >= 3.0:
            return TouchReaction(
                event="scared",
                pose="scared",
                duration_ms=2600,
                gesture="recoil",
                particle="sweat",
            )
        return TouchReaction(
            event="poke",
            pose="scared",
            duration_ms=1600,
            gesture="recoil",
            particle="sweat",
        )

    def reset_shake(self) -> None:
        self._shake_flips = 0
        self._shake_sign = 0
        self._shake_clock = 0.0

    def feed_drag_delta(self, dx: float, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.monotonic()
        if abs(dx) < 10.0:
            return
        if ts - self._shake_clock > 0.65:
            self._shake_flips = 0
            self._shake_sign = 0
        sign = 1 if dx > 0 else -1
        if self._shake_sign != 0 and sign != self._shake_sign:
            self._shake_flips += 1
            self._shake_clock = ts
        elif self._shake_sign == 0:
            self._shake_clock = ts
        self._shake_sign = sign

    def consume_shaken(self) -> Optional[TouchReaction]:
        flips = self._shake_flips
        self.reset_shake()
        if flips >= 4:
            return TouchReaction(
                event="shaken",
                pose="scared",
                duration_ms=3200,
                gesture="wobble",
                particle="sweat",
            )
        return None

    def on_ward_charm(self) -> TouchReaction:
        """主动请藿藿贴一张十王司镇邪符。"""
        self.last_interact_ts = time.monotonic()
        return TouchReaction(
            event="ward_charm",
            pose="watching",
            duration_ms=3600,
            gesture="hop",
            particle="talisman",
        )

    def check_idle_vignette(self, now: Optional[float] = None) -> Optional[TouchReaction]:
        """安静待机一段时间后，随机上演一个贴合原作的小动作小剧场（频率克制不打扰）。"""
        ts = now if now is not None else time.monotonic()
        if ts < self._next_vignette_ts or ts < self.puffed_until:
            return None
        # 刚互动过 20 秒内不抢戏
        if ts - self.last_interact_ts < 20.0:
            self._next_vignette_ts = ts + random.uniform(25.0, 45.0)
            return None

        self._next_vignette_ts = ts + random.uniform(65.0, 120.0)
        vignettes = (
            TouchReaction("daydream", "thinking", 3400, gesture="tilt", particle=""),
            TouchReaction("ward_charm", "watching", 3400, gesture="pop", particle="talisman"),
            TouchReaction("flag_practice", "happy", 3200, gesture="hop", particle="sparkles"),
            TouchReaction("resign_doodle", "thinking", 3400, gesture="tilt", particle="sweat"),
        )
        return random.choice(vignettes)

    def check_ambient_care(self, now_dt: Optional[datetime] = None) -> Optional[str]:
        """定时检测是否需要发出深夜催睡或连续使用 2 小时休息提醒。"""
        ts = time.monotonic()
        dt = now_dt or datetime.now()
        if is_late_night(dt) and (ts - self._last_late_notice_ts >= 3600 * 3):
            self._last_late_notice_ts = ts
            return "late_night"
        if (ts - self._session_start_ts >= 3600 * 2) and (ts - self._last_long_notice_ts >= 3600 * 2):
            self._last_long_notice_ts = ts
            return "long_session"
        return None
