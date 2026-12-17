"""PySide6 藿藿透明桌宠主窗体：融合 Hagemi 交互导演、手写台词、粒子特效与精确松手惯性。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from pathlib import Path
import random
import time
from typing import Optional

import psutil
from PIL import Image, ImageFilter
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from config import ASSETS_DIR, PetConfig
from director import TouchMoodDirector, TouchReaction, time_of_day
from lines import pick_line
from memory_store import MemoryStore
from observer import ChatWorker, ScreenObserverWorker
from ollama_client import OllamaPetClient
from voice_input import VoiceInputManager


POSE_NAMES = (
    "idle",
    "happy",
    "watching",
    "thinking",
    "scared",
    "puffed",
    "sleep",
)


@dataclass
class Particle:
    kind: str  # hearts | sparkles | sweat | steam | talisman
    x: float
    y: float
    vx: float
    vy: float
    born: float
    life: float
    size: float


class SpriteLibrary:
    """加载 assets/huohuo/*.png 高清透明 Q 版立绘，按屏幕实际物理像素 (HiDPI) 用 Lanczos 锐利缩放。"""

    def __init__(self, assets_dir: Path) -> None:
        self.assets_dir = assets_dir
        self._originals: dict[str, Image.Image] = {}
        self._scaled_cache: dict[tuple[str, int, int], QPixmap] = {}
        self.reload()

    def reload(self) -> None:
        self._originals.clear()
        self._scaled_cache.clear()
        if not self.assets_dir.exists():
            return
        for name in POSE_NAMES:
            p = self.assets_dir / f"{name}.png"
            if p.exists():
                try:
                    with Image.open(p) as im:
                        self._originals[name] = im.convert("RGBA")
                except Exception:
                    continue

    @property
    def has_sprites(self) -> bool:
        return "idle" in self._originals

    @staticmethod
    def _pil_to_qpixmap(img: Image.Image, dpr: float) -> QPixmap:
        data = img.tobytes("raw", "RGBA")
        qimg = QImage(data, img.width, img.height, img.width * 4, QImage.Format.Format_RGBA8888)
        pix = QPixmap.fromImage(qimg.copy())
        pix.setDevicePixelRatio(dpr)
        return pix

    def get(self, pose: str, logical_px: int, dpr: float = 1.0) -> Optional[QPixmap]:
        actual = pose if pose in self._originals else "idle"
        if actual not in self._originals:
            return None
        safe_dpr = max(1.0, float(dpr))
        phys_px = max(1, int(round(logical_px * safe_dpr)))
        dpr_key = int(round(safe_dpr * 100))
        key = (actual, phys_px, dpr_key)
        if key not in self._scaled_cache:
            src = self._originals[actual]
            resized = src.resize((phys_px, phys_px), Image.Resampling.LANCZOS)
            # 缩小到桌面尺寸后仅对 RGB 做极轻微锐化，保留线稿与瞳孔高光清晰度
            r, g, b, a = resized.split()
            rgb = Image.merge("RGB", (r, g, b)).filter(
                ImageFilter.UnsharpMask(radius=0.75, percent=55, threshold=2)
            )
            r2, g2, b2 = rgb.split()
            crisp = Image.merge("RGBA", (r2, g2, b2, a))
            self._scaled_cache[key] = self._pil_to_qpixmap(crisp, safe_dpr)
        return self._scaled_cache[key]

    def tray_icon(self) -> QIcon:
        pix = self.get("idle", 64, dpr=1.0)
        if pix is not None:
            return QIcon(pix)
        return create_fallback_tray_icon()


def create_fallback_tray_icon() -> QIcon:
    """无 PNG 素材时的 Q 版绿发小狐耳托盘图标兜底。"""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#2F483B"), 3))
    p.setBrush(QBrush(QColor("#9ED9B5")))
    for pts in (((14, 26), (17, 7), (30, 18)), ((50, 26), (47, 7), (34, 18))):
        ear = QPainterPath()
        ear.moveTo(*pts[0])
        ear.lineTo(*pts[1])
        ear.lineTo(*pts[2])
        ear.closeSubpath()
        p.drawPath(ear)
    p.setBrush(QBrush(QColor("#FFF3E8")))
    p.drawEllipse(12, 16, 40, 38)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor("#2D7A5E")))
    p.drawEllipse(22, 31, 6, 8)
    p.drawEllipse(36, 31, 6, 8)
    p.setBrush(QBrush(QColor(255, 150, 165, 160)))
    p.drawEllipse(15, 39, 8, 5)
    p.drawEllipse(41, 39, 8, 5)
    p.end()
    return QIcon(pix)


class SpeechBubble(QWidget):
    """桌宠头顶悬浮的圆角聊天气泡，点击打开对话。"""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaximumWidth(295)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 13, 14)

        self._label = QLabel("")
        self._label.setWordWrap(True)
        self._label.setFont(QFont("Microsoft YaHei UI", 9))
        self._label.setStyleSheet("color: #20312A; background: transparent;")
        layout.addWidget(self._label)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, anchor_pet: QWidget, duration_ms: int = 8500) -> None:
        clean = text.strip()
        if not clean:
            return
        self._label.setText(clean)
        self.adjustSize()

        pet_geo = anchor_pet.geometry()
        screen_geo = (
            QApplication.screenAt(pet_geo.center()) or QApplication.primaryScreen()
        ).availableGeometry()

        x = pet_geo.center().x() - self.width() // 2
        y = pet_geo.top() - self.height() - 4
        if y < screen_geo.top() + 8:
            y = pet_geo.bottom() + 4
        x = max(screen_geo.left() + 8, min(x, screen_geo.right() - self.width() - 8))

        self.move(x, y)
        self.show()
        self.raise_()
        auto_ms = max(duration_ms, min(15000, len(clean) * 250))
        self._hide_timer.start(auto_ms)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.hide()
        self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(2, 2, self.width() - 4, self.height() - 8)
        border = QColor("#9FD5B9")
        fill = QColor(252, 255, 252, 246)
        p.setPen(QPen(border, 1.8))
        p.setBrush(QBrush(fill))
        p.drawRoundedRect(rect, 14, 14)

        cx = self.width() / 2.0
        tip = QPainterPath()
        tip.moveTo(cx - 7, self.height() - 6)
        tip.lineTo(cx, self.height() - 1)
        tip.lineTo(cx + 7, self.height() - 6)
        tip.closeSubpath()
        p.fillPath(tip, fill)
        p.end()


class ChatMemoryDialog(QDialog):
    """对话窗口 + 记忆本管理抽屉（十王司青碧配色主题）。"""

    send_requested = Signal(str, bool)  # text, force_vision
    manual_observe_requested = Signal()
    auto_observe_toggled = Signal(bool)
    voice_once_requested = Signal()
    continuous_voice_toggled = Signal(bool)

    def __init__(
        self,
        config: PetConfig,
        memory: MemoryStore,
        sprites: SpriteLibrary,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.memory = memory
        self.sprites = sprites

        self.setWindowTitle(f"{config.pet_name} · 十王司见习判官（对话与记忆本）")
        self.setWindowIcon(sprites.tray_icon())
        self.resize(520, 580)
        self.setStyleSheet(
            """
            QDialog { background-color: #131B1A; color: #E8F4EF; font-family: 'Microsoft YaHei UI'; }
            QTabWidget::pane { border: 1px solid #28423B; border-radius: 8px; background: #192422; }
            QTabBar::tab { background: #1E2D2A; color: #9BBDB1; padding: 8px 18px; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 4px; }
            QTabBar::tab:selected { background: #2A4A40; color: #FFFFFF; font-weight: bold; }
            QTextBrowser { background: #111817; border: 1px solid #263E37; border-radius: 8px; padding: 8px; color: #E6F3EE; font-size: 13px; }
            QLineEdit { background: #101716; border: 1px solid #2E4F45; border-radius: 8px; padding: 8px 10px; color: #FFFFFF; font-size: 13px; }
            QLineEdit:focus { border-color: #5CE0B3; }
            QPushButton { background: #296A57; color: #FFFFFF; border: none; border-radius: 8px; padding: 7px 14px; font-size: 12px; }
            QPushButton:hover { background: #34846C; }
            QPushButton:disabled { background: #22302C; color: #6F8B82; }
            QPushButton#visionBtn { background: #3F5E8C; }
            QPushButton#visionBtn:hover { background: #4F74AB; }
            QPushButton#voiceBtn { background: #2F6660; }
            QPushButton#voiceBtn:hover { background: #3B7D76; }
            QPushButton#voiceBtn[recording="true"] { background: #B84255; }
            QPushButton#dangerBtn { background: #7A303E; }
            QPushButton#dangerBtn:hover { background: #963B4C; }
            QListWidget { background: #111817; border: 1px solid #263E37; border-radius: 8px; color: #DEEEE8; font-size: 12px; }
            QListWidget::item { padding: 6px; border-bottom: 1px solid #1E302B; }
            QLabel#statusBar { color: #95BDB0; font-size: 12px; }
            QCheckBox { color: #C5E2D7; font-size: 12px; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)

        # 顶部头像 + 状态栏
        top_row = QHBoxLayout()
        avatar_lbl = QLabel()
        avatar_pix = sprites.get("idle", 42, dpr=self.devicePixelRatioF())
        if avatar_pix:
            avatar_lbl.setPixmap(avatar_pix)
            avatar_lbl.setFixedSize(44, 44)
            top_row.addWidget(avatar_lbl)

        self.status_label = QLabel("正在连接本地千问模型...")
        self.status_label.setObjectName("statusBar")
        self.status_label.setWordWrap(True)
        top_row.addWidget(self.status_label, 1)

        self.auto_obs_cb = QCheckBox("自动看屏")
        self.auto_obs_cb.setChecked(True)
        self.auto_obs_cb.toggled.connect(self.auto_observe_toggled.emit)
        top_row.addWidget(self.auto_obs_cb)

        self.cont_voice_cb = QCheckBox("🎙️ 持续聆听")
        self.cont_voice_cb.setToolTip("开启后藿藿会持续听你说话并自动回应（本地离线识别）")
        self.cont_voice_cb.toggled.connect(self.continuous_voice_toggled.emit)
        top_row.addWidget(self.cont_voice_cb)
        root.addLayout(top_row)

        # 标签页
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- Tab 1: 对话 ---
        chat_tab = QWidget()
        chat_layout = QVBoxLayout(chat_tab)
        chat_layout.setContentsMargins(10, 10, 10, 10)
        chat_layout.setSpacing(8)

        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(False)
        chat_layout.addWidget(self.chat_view, 1)

        opt_row = QHBoxLayout()
        self.smart_vision_cb = QCheckBox("自动识别“看屏幕/这是啥”意图")
        self.smart_vision_cb.setChecked(True)
        opt_row.addWidget(self.smart_vision_cb)
        opt_row.addStretch()

        self.peek_btn = QPushButton("📜 举符纸看一眼")
        self.peek_btn.clicked.connect(self.manual_observe_requested.emit)
        opt_row.addWidget(self.peek_btn)
        chat_layout.addLayout(opt_row)

        input_row = QHBoxLayout()
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText(
            f"和 {config.pet_name} 聊聊吧…（说“记住我喜欢…”可写入长期记忆）"
        )
        self.input_box.returnPressed.connect(lambda: self._emit_send(force_vision=False))
        input_row.addWidget(self.input_box, 1)

        self.voice_btn = QPushButton("🎤 语音")
        self.voice_btn.setObjectName("voiceBtn")
        self.voice_btn.setToolTip("点击开始说话，说完停顿或再点一次即可自动识别并发送")
        self.voice_btn.clicked.connect(self.voice_once_requested.emit)
        input_row.addWidget(self.voice_btn)

        self.send_btn = QPushButton("发送")
        self.send_btn.clicked.connect(lambda: self._emit_send(force_vision=False))
        input_row.addWidget(self.send_btn)

        self.send_vision_btn = QPushButton("👀 带图发")
        self.send_vision_btn.setObjectName("visionBtn")
        self.send_vision_btn.setToolTip("附带当前实时截屏让藿藿看一眼再回答（约25秒）")
        self.send_vision_btn.clicked.connect(lambda: self._emit_send(force_vision=True))
        input_row.addWidget(self.send_vision_btn)
        chat_layout.addLayout(input_row)

        self.tabs.addTab(chat_tab, "💬 对话")

        # --- Tab 2: 记忆本 ---
        mem_tab = QWidget()
        mem_layout = QVBoxLayout(mem_tab)
        mem_layout.setContentsMargins(10, 10, 10, 10)
        mem_layout.setSpacing(8)

        mem_layout.addWidget(QLabel("⭐ 长期记住的信息（聊天中说“记住…”自动收录）"))
        self.facts_list = QListWidget()
        self.facts_list.setMaximumHeight(92)
        mem_layout.addWidget(self.facts_list)

        fact_add_row = QHBoxLayout()
        self.fact_key_input = QLineEdit()
        self.fact_key_input.setPlaceholderText("标签（如：喜欢的番）")
        self.fact_key_input.setMaximumWidth(140)
        self.fact_val_input = QLineEdit()
        self.fact_val_input.setPlaceholderText("内容（如：最喜欢看科幻悬疑）")
        add_fact_btn = QPushButton("添加记忆")
        add_fact_btn.clicked.connect(self._add_manual_fact)
        del_fact_btn = QPushButton("删选中")
        del_fact_btn.clicked.connect(self._delete_selected_fact)
        fact_add_row.addWidget(self.fact_key_input)
        fact_add_row.addWidget(self.fact_val_input, 1)
        fact_add_row.addWidget(add_fact_btn)
        fact_add_row.addWidget(del_fact_btn)
        mem_layout.addLayout(fact_add_row)

        app_header = QHBoxLayout()
        app_header.addWidget(QLabel("📚 学会认识的软件（纠正或看屏后自动记住）"))
        app_header.addStretch()
        del_app_btn = QPushButton("忘记选中软件")
        del_app_btn.clicked.connect(self._delete_selected_app)
        app_header.addWidget(del_app_btn)
        mem_layout.addLayout(app_header)

        self.apps_list = QListWidget()
        self.apps_list.setMaximumHeight(90)
        mem_layout.addWidget(self.apps_list)

        obs_header = QHBoxLayout()
        obs_header.addWidget(QLabel("👀 屏幕观察时间线（最新在前）"))
        obs_header.addStretch()
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh_memory_lists)
        del_obs_btn = QPushButton("删选中")
        del_obs_btn.clicked.connect(self._delete_selected_obs)
        clear_obs_btn = QPushButton("清空看屏记录")
        clear_obs_btn.setObjectName("dangerBtn")
        clear_obs_btn.clicked.connect(self._clear_all_obs)
        obs_header.addWidget(refresh_btn)
        obs_header.addWidget(del_obs_btn)
        obs_header.addWidget(clear_obs_btn)
        mem_layout.addLayout(obs_header)

        self.obs_list = QListWidget()
        mem_layout.addWidget(self.obs_list, 1)

        self.tabs.addTab(mem_tab, "🧠 记忆本")

        self.load_initial_history()
        self.refresh_memory_lists()

    def set_status(self, text: str) -> None:
        avail_gb = psutil.virtual_memory().available / (1024**3)
        self.status_label.setText(f"{text}  |  空闲内存 {avail_gb:.1f}GB")

    def set_busy(self, busy: bool) -> None:
        self.send_btn.setDisabled(busy)
        self.send_vision_btn.setDisabled(busy)
        self.input_box.setDisabled(busy)

    def set_voice_mode_ui(self, mode: str) -> None:
        is_once = mode == "push_once"
        is_cont = mode == "continuous"
        if is_once:
            self.voice_btn.setText("⏹ 停止")
        elif is_cont:
            self.voice_btn.setText("🎙️ 聆听中")
        else:
            self.voice_btn.setText("🎤 语音")
        self.voice_btn.setProperty("recording", is_once or is_cont)
        self.voice_btn.style().unpolish(self.voice_btn)
        self.voice_btn.style().polish(self.voice_btn)
        if self.cont_voice_cb.isChecked() != is_cont:
            self.cont_voice_cb.blockSignals(True)
            self.cont_voice_cb.setChecked(is_cont)
            self.cont_voice_cb.blockSignals(False)

    def _emit_send(self, force_vision: bool) -> None:
        text = self.input_box.text().strip()
        if not text:
            return
        use_vision = force_vision
        if not use_vision and self.smart_vision_cb.isChecked():
            if any(k in text for k in self.config.vision_trigger_keywords):
                use_vision = True
        self.input_box.clear()
        self.append_chat_line("你", text, tag="👀 附带截屏" if use_vision else "")
        self.send_requested.emit(text, use_vision)

    def append_chat_line(self, speaker: str, content: str, tag: str = "") -> None:
        is_user = speaker == "你"
        color = "#8BE3FF" if is_user else "#8DF0B8"
        tag_html = (
            f" <span style='color:#7EA79A; font-size:11px;'>[{tag}]</span>"
            if tag
            else ""
        )
        safe = (
            content.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
        )
        html = (
            f"<div style='margin:6px 0;'>"
            f"<b style='color:{color};'>{speaker}</b>{tag_html}<br>"
            f"<span style='color:#E9F5F0;'>{safe}</span>"
            f"</div>"
        )
        self.chat_view.append(html)
        sb = self.chat_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def load_initial_history(self) -> None:
        records = self.memory.get_recent_chat(limit=12)
        if not records:
            self.append_chat_line(
                self.config.pet_name,
                "呜……你好呀！我是十王司见习判官藿藿，会乖乖蹲在桌面上帮你留意屏幕并记在小本本里。摸摸我的头可以安抚我，千万别一直戳我把我惹生气哦！",
            )
            return
        for r in records:
            speaker = "你" if r.role == "user" else self.config.pet_name
            tag = "👀 看屏" if r.used_vision else ""
            self.append_chat_line(speaker, r.content, tag=tag)

    def refresh_memory_lists(self) -> None:
        self.facts_list.clear()
        for fact in self.memory.get_all_facts():
            item = QListWidgetItem(f"[{fact.key}] {fact.value}")
            item.setData(Qt.ItemDataRole.UserRole, fact.key)
            self.facts_list.addItem(item)

        self.apps_list.clear()
        for app in self.memory.get_all_app_profiles():
            src_tag = "主人教的" if app.source == "user" else "看屏学会"
            desc = f" · {app.description}" if app.description else ""
            item = QListWidgetItem(f"[{src_tag}] {app.display_name} -> {app.category}{desc}")
            item.setData(Qt.ItemDataRole.UserRole, app.process_name)
            self.apps_list.addItem(item)

        self.obs_list.clear()
        for obs in self.memory.get_recent_observations(limit=40):
            ts = obs.created_at[5:16]
            kw = f"  #{obs.keywords}" if obs.keywords else ""
            label = f"[{ts}] ({obs.process_name}) {obs.summary}{kw}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, obs.id)
            self.obs_list.addItem(item)

    def _add_manual_fact(self) -> None:
        key = self.fact_key_input.text().strip()
        val = self.fact_val_input.text().strip()
        if not key or not val:
            return
        self.memory.upsert_fact(key, val)
        self.fact_key_input.clear()
        self.fact_val_input.clear()
        self.refresh_memory_lists()

    def _delete_selected_fact(self) -> None:
        item = self.facts_list.currentItem()
        if not item:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        self.memory.delete_fact(key)
        self.refresh_memory_lists()

    def _delete_selected_app(self) -> None:
        item = self.apps_list.currentItem()
        if not item:
            return
        proc = item.data(Qt.ItemDataRole.UserRole)
        self.memory.delete_app_profile(proc)
        self.refresh_memory_lists()

    def _delete_selected_obs(self) -> None:
        item = self.obs_list.currentItem()
        if not item:
            return
        obs_id = item.data(Qt.ItemDataRole.UserRole)
        self.memory.delete_observation(obs_id)
        self.refresh_memory_lists()

    def _clear_all_obs(self) -> None:
        ans = QMessageBox.question(
            self,
            "清空确认",
            "确定要清空全部屏幕观察记录吗？（长期事实、软件认识本与聊天记录会保留）",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.memory.clear_observations()
            self.refresh_memory_lists()


class DesktopPetWindow(QWidget):
    """置顶透明无边框藿藿桌宠主窗体（支持立绘精灵、摸头/戳刺/摇晃/贴边探头、粒子与惯性物理）。"""

    def __init__(
        self,
        config: PetConfig,
        client: OllamaPetClient,
        memory: MemoryStore,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.config = config
        self.client = client
        self.memory = memory
        self.sprites = SpriteLibrary(ASSETS_DIR)
        self.director = TouchMoodDirector()

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pet_size = config.pet_size_px
        self.setFixedSize(self._pet_size, self._pet_size)

        # 姿势与 Hagemi 风格覆盖状态管理
        self._base_state = "idle"
        self._override_state: Optional[str] = None
        self._override_until: float = 0.0
        self._prev_pose: Optional[str] = None
        self._shown_pose: str = "idle"
        self._fade_start: float = 0.0

        # 微动作手势与粒子特效
        self._gesture_name: str = ""
        self._gesture_start: float = 0.0
        self._gesture_ms: float = 0.0
        self._particles: list[Particle] = []

        # 动画帧状态
        self._tick = 0
        self._last_anim_ts = time.monotonic()

        # 拖拽与精确松手惯性状态
        self._drag_offset: Optional[QPoint] = None
        self._dragging = False
        self._last_drag_global_x: float = 0.0
        self._drag_history: deque[tuple[float, float, float]] = deque(maxlen=48)
        self._pos_x: float = 0.0
        self._pos_y: float = 0.0
        self._vx: float = 0.0
        self._vy: float = 0.0
        self._tilt_deg: float = 0.0
        self._last_physics_ts: float = 0.0
        self._bounce_squash: float = 0.0
        self._active_chat_worker: Optional[ChatWorker] = None
        self._voice_listening: bool = False
        self._voice_level: float = 0.0

        # 气泡与对话抽屉
        self.bubble = SpeechBubble()
        self.bubble.clicked.connect(self.open_chat_dialog)

        self.chat_dialog = ChatMemoryDialog(config, memory, self.sprites)
        self.chat_dialog.send_requested.connect(self._handle_user_chat)
        self.chat_dialog.manual_observe_requested.connect(self.trigger_peek_now)
        self.chat_dialog.auto_observe_toggled.connect(self._toggle_auto_observe)
        self.chat_dialog.voice_once_requested.connect(self._toggle_voice_once)
        self.chat_dialog.continuous_voice_toggled.connect(self._toggle_continuous_voice)

        # 后台观察线程
        self.observer = ScreenObserverWorker(config, client, memory)
        self.observer.state_changed.connect(self._on_observer_state)
        self.observer.status_text_changed.connect(self.chat_dialog.set_status)
        self.observer.observation_saved.connect(self._on_observation_saved)
        self.observer.proactive_comment.connect(self._on_proactive_comment)

        # 本地离线语音输入线程（未开启语音时休眠零开销）
        self.voice = VoiceInputManager(config)
        self.voice.transcript_ready.connect(self._on_voice_transcript)
        self.voice.status_changed.connect(self.chat_dialog.set_status)
        self.voice.listening_active_changed.connect(self._on_voice_listening_changed)
        self.voice.speech_level_changed.connect(self._on_voice_level_changed)
        self.voice.mode_changed.connect(self._on_voice_mode_changed)
        self.voice.error_occurred.connect(self._on_voice_error)
        self.voice.start()

        # 动画定时器 (~30 FPS，低开销丝滑呼吸/手势/粒子)
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self._anim_timer.start(33)

        # 惯性物理定时器 (~83 FPS，仅在松手滑行时激活)
        self._physics_timer = QTimer(self)
        self._physics_timer.setInterval(12)
        self._physics_timer.timeout.connect(self._on_physics_tick)

        # 久坐与深夜关怀定时检查（每 60 秒）
        self._ambient_timer = QTimer(self)
        self._ambient_timer.timeout.connect(self._check_ambient_care)
        self._ambient_timer.start(60_000)

        # 初始放在主屏幕右下角
        screen_geo = QApplication.primaryScreen().availableGeometry()
        self.move(
            screen_geo.right() - self.width() - 28,
            screen_geo.bottom() - self.height() - 24,
        )

        self._setup_tray()
        self._check_health_and_start()

    def _current_pose(self) -> str:
        now = time.monotonic()
        if self._override_state and now < self._override_until:
            return self._override_state
        if self._override_state:
            self._override_state = None
        return self._base_state

    def _set_base_state(self, state: str) -> None:
        self._base_state = state
        self._sync_pose_transition()

    def _override_pose(self, pose: str, duration_ms: int) -> None:
        self._override_state = pose
        self._override_until = time.monotonic() + duration_ms / 1000.0
        self._sync_pose_transition()

    def _sync_pose_transition(self) -> None:
        target = self._current_pose()
        if target != self._shown_pose:
            self._prev_pose = self._shown_pose
            self._shown_pose = target
            self._fade_start = time.monotonic()
        self.update()

    def _play_gesture(self, name: str, ms: float) -> None:
        self._gesture_name = name
        self._gesture_start = time.monotonic()
        self._gesture_ms = ms

    def _spawn_particles(self, kind: str, count: int = 5) -> None:
        now = time.monotonic()
        cx = self.width() / 2.0
        cy = self.height() * 0.36
        for _ in range(count):
            angle = random.uniform(-math.pi * 0.85, -math.pi * 0.15)
            speed = random.uniform(28.0, 72.0)
            self._particles.append(
                Particle(
                    kind=kind,
                    x=cx + random.uniform(-28, 28),
                    y=cy + random.uniform(-16, 16),
                    vx=math.cos(angle) * speed,
                    vy=math.sin(angle) * speed - 12.0,
                    born=now,
                    life=random.uniform(0.7, 1.25),
                    size=random.uniform(11.0, 16.0),
                )
            )

    def _apply_reaction(self, reaction: TouchReaction, speak: bool = True) -> None:
        self._override_pose(reaction.pose, reaction.duration_ms)
        if reaction.gesture:
            ms_map = {
                "hop": 540,
                "recoil": 400,
                "pop": 300,
                "wobble": 1200,
                "tilt": 1600,
            }
            self._play_gesture(reaction.gesture, ms_map.get(reaction.gesture, 500))
        if reaction.particle:
            self._spawn_particles(reaction.particle, count=5)
        if speak:
            line = pick_line(reaction.event)
            if line:
                self.bubble.show_message(line, self, duration_ms=6500)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.sprites.tray_icon(), self)
        self.tray.setToolTip(f"{self.config.pet_name} - 本地千问视觉桌宠")

        menu = QMenu()
        act_chat = QAction("💬 打开对话与记忆本", self)
        act_chat.triggered.connect(self.open_chat_dialog)
        menu.addAction(act_chat)

        act_pat = QAction("🤚 摸摸藿藿的头", self)
        act_pat.triggered.connect(self._pat_head_action)
        menu.addAction(act_pat)

        act_ward = QAction("🧿 请藿藿贴张镇邪符", self)
        act_ward.triggered.connect(self._ward_charm_action)
        menu.addAction(act_ward)

        act_peek = QAction("📜 立即举符纸看屏", self)
        act_peek.triggered.connect(self.trigger_peek_now)
        menu.addAction(act_peek)

        act_voice_once = QAction("🎤 语音说一句", self)
        act_voice_once.triggered.connect(self._toggle_voice_once)
        menu.addAction(act_voice_once)

        self.act_cont_voice = QAction("🎙️ 持续聆听自动回复", self)
        self.act_cont_voice.setCheckable(True)
        self.act_cont_voice.toggled.connect(self._toggle_continuous_voice)
        menu.addAction(self.act_cont_voice)

        self.act_auto = QAction("👁️ 自动看屏（每45秒变化触发）", self)
        self.act_auto.setCheckable(True)
        self.act_auto.setChecked(True)
        self.act_auto.toggled.connect(self._toggle_auto_observe)
        menu.addAction(self.act_auto)

        self.act_sleep = QAction("💤 休眠打盹", self)
        self.act_sleep.setCheckable(True)
        self.act_sleep.toggled.connect(self._toggle_sleep)
        menu.addAction(self.act_sleep)

        menu.addSeparator()
        act_quit = QAction("退出桌宠", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _check_health_and_start(self) -> None:
        ok, msg = self.client.health_check()
        self.chat_dialog.set_status(msg)
        greet_key = f"greet_{time_of_day()}"
        greet_line = pick_line(greet_key, f"你好呀，我是{self.config.pet_name}！")
        if ok:
            self._override_pose("happy", 2800)
            self._play_gesture("hop", 600)
            self._spawn_particles("sparkles", count=6)
            self.bubble.show_message(greet_line, self, duration_ms=7500)
            self.observer.start()
        else:
            self._override_pose("scared", 4000)
            self.bubble.show_message(
                f"呜……连不上 Ollama（{msg}），我暂时看不清屏幕呀……",
                self,
                duration_ms=11000,
            )

    def _check_ambient_care(self) -> None:
        if self.act_sleep.isChecked():
            return
        event = self.director.check_ambient_care()
        if not event:
            return
        pose = "sleep" if event == "late_night" else "happy"
        self._override_pose(pose, 4200)
        self.bubble.show_message(pick_line(event), self, duration_ms=9500)

    def _pat_head_action(self) -> None:
        reaction = self.director.on_pat_head()
        if reaction:
            self._apply_reaction(reaction)

    def _ward_charm_action(self) -> None:
        if self.act_sleep.isChecked():
            self.act_sleep.setChecked(False)
        self._apply_reaction(self.director.on_ward_charm())

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_chat_dialog()

    def open_chat_dialog(self) -> None:
        self.chat_dialog.refresh_memory_lists()
        self.chat_dialog.show()
        self.chat_dialog.raise_()
        self.chat_dialog.activateWindow()
        self.chat_dialog.input_box.setFocus()

    def trigger_peek_now(self) -> None:
        if self.act_sleep.isChecked():
            self.act_sleep.setChecked(False)
        self._override_pose("watching", 3000)
        self._spawn_particles("talisman", count=4)
        self.bubble.show_message(pick_line("peek_start"), self, duration_ms=6500)
        if not self.observer.isRunning():
            self.observer.start()
        self.observer.trigger_manual_observe()

    def _toggle_auto_observe(self, enabled: bool) -> None:
        if self.act_auto.isChecked() != enabled:
            self.act_auto.setChecked(enabled)
        if self.chat_dialog.auto_obs_cb.isChecked() != enabled:
            self.chat_dialog.auto_obs_cb.setChecked(enabled)
        self.observer.set_auto_enabled(enabled)

    def _toggle_sleep(self, sleeping: bool) -> None:
        self.observer.set_sleeping(sleeping)
        self.voice.set_sleeping(sleeping)
        if sleeping:
            self._override_state = None
            self._set_base_state("sleep")
            self.bubble.show_message(pick_line("sleep"), self, duration_ms=5000)
        else:
            self._set_base_state("idle")
            self._override_pose("happy", 2200)
            self._play_gesture("hop", 520)
            self.bubble.show_message(pick_line("wake"), self, duration_ms=5000)

    # --- 语音输入与持续聆听回调 ---
    def _toggle_voice_once(self) -> None:
        if self.act_sleep.isChecked():
            self.act_sleep.setChecked(False)
        cur = self.voice.mode
        if cur == "push_once":
            self.voice.finish_once()
        elif cur == "continuous":
            self._toggle_continuous_voice(False)
        else:
            self._override_pose("watching", 2500)
            self.bubble.show_message("我在听呢，请说吧……", self, duration_ms=4000)
            self.voice.start_once()

    def _toggle_continuous_voice(self, enabled: bool) -> None:
        if enabled and self.act_sleep.isChecked():
            self.act_sleep.setChecked(False)
        if self.act_cont_voice.isChecked() != enabled:
            self.act_cont_voice.blockSignals(True)
            self.act_cont_voice.setChecked(enabled)
            self.act_cont_voice.blockSignals(False)
        self.voice.set_continuous_mode(enabled)
        if enabled:
            self._override_pose("happy", 2200)
            self.bubble.show_message(
                "好呀，持续聆听模式打开啦！你直接开口说话，藿藿听到就会回应你。",
                self,
                duration_ms=6000,
            )
        else:
            self.bubble.show_message("持续聆听已关闭，需要时再叫我哦。", self, duration_ms=4000)

    def _on_voice_mode_changed(self, mode: str) -> None:
        self.chat_dialog.set_voice_mode_ui(mode)
        is_cont = mode == "continuous"
        if self.act_cont_voice.isChecked() != is_cont:
            self.act_cont_voice.blockSignals(True)
            self.act_cont_voice.setChecked(is_cont)
            self.act_cont_voice.blockSignals(False)

    def _on_voice_listening_changed(self, active: bool) -> None:
        self._voice_listening = active
        if not active:
            self._voice_level = 0.0
        self.update()

    def _on_voice_level_changed(self, level: float) -> None:
        self._voice_level = level
        if self._voice_listening:
            self.update()

    def _on_voice_transcript(self, text: str) -> None:
        if self._active_chat_worker and self._active_chat_worker.isRunning():
            return
        use_vision = False
        if self.chat_dialog.smart_vision_cb.isChecked():
            if any(k in text for k in self.config.vision_trigger_keywords):
                use_vision = True
        tag = "🎤 语音 + 👀 截屏" if use_vision else "🎤 语音"
        self.chat_dialog.append_chat_line("你", text, tag=tag)
        self._handle_user_chat(text, use_vision)

    def _on_voice_error(self, err: str) -> None:
        self.chat_dialog.set_status(err)
        self.bubble.show_message(f"呜……{err}", self, duration_ms=7000)

    def _on_observer_state(self, state: str) -> None:
        if self._active_chat_worker and self._active_chat_worker.isRunning():
            return
        self._set_base_state(state)

    def _on_observation_saved(self, summary: str, comment: str, elapsed: float) -> None:
        if self.chat_dialog.isVisible():
            self.chat_dialog.refresh_memory_lists()

    def _on_proactive_comment(self, text: str) -> None:
        self._override_pose("happy", 4500)
        self._play_gesture("hop", 520)
        self.bubble.show_message(text, self, duration_ms=9500)

    def _handle_user_chat(self, user_text: str, use_vision: bool) -> None:
        if self._active_chat_worker and self._active_chat_worker.isRunning():
            return
        self.voice.set_paused_for_reply(True)
        self.chat_dialog.set_busy(True)
        self._set_base_state("watching" if use_vision else "thinking")
        hint = "举着符纸看屏幕中（约25秒）..." if use_vision else "翻小本本回忆中..."
        self.chat_dialog.set_status(hint)
        self.bubble.show_message(hint, self, duration_ms=5000)

        worker = ChatWorker(
            config=self.config,
            client=self.client,
            memory=self.memory,
            user_text=user_text,
            external_window=self.observer.last_external_window,
            use_vision=use_vision,
        )
        worker.reply_ready.connect(self._on_chat_reply)
        worker.error_occurred.connect(self._on_chat_error)
        self._active_chat_worker = worker
        worker.start()

    def _on_chat_reply(
        self, content: str, elapsed: float, used_vision: bool, mood: str
    ) -> None:
        self.voice.set_paused_for_reply(False)
        self.chat_dialog.set_busy(False)
        tag = f"{'👀 看屏' if used_vision else '⚡ 记忆'} · {elapsed:.1f}s"
        self.chat_dialog.append_chat_line(self.config.pet_name, content, tag=tag)
        self.chat_dialog.set_status(f"回复完成（{elapsed:.1f}s）")
        self.chat_dialog.refresh_memory_lists()

        self._set_base_state("sleep" if self.act_sleep.isChecked() else "idle")
        target_pose = mood if mood in POSE_NAMES else "happy"
        self._override_pose(target_pose, 4800)
        if target_pose == "puffed":
            self._play_gesture("pop", 320)
            self._spawn_particles("steam", count=5)
        elif target_pose == "scared":
            self._play_gesture("recoil", 380)
            self._spawn_particles("sweat", count=4)
        else:
            self._play_gesture("hop", 540)
            self._spawn_particles("sparkles", count=4)
        self.bubble.show_message(content, self, duration_ms=10500)

    def _on_chat_error(self, err: str) -> None:
        self.voice.set_paused_for_reply(False)
        self.chat_dialog.set_busy(False)
        self.chat_dialog.append_chat_line("系统", f"调用 Ollama 失败：{err}")
        self.chat_dialog.set_status("推理出错，请检查 Ollama 是否运行")
        self._set_base_state("idle")
        self._override_pose("scared", 3000)

    # --- 鼠标拖拽、精确瞬时速度惯性滑行、边缘反弹、摸头/戳刺、缩放 ---
    def _stop_inertia(self) -> None:
        self._vx = 0.0
        self._vy = 0.0
        if self._physics_timer.isActive():
            self._physics_timer.stop()

    def _compute_release_velocity(self, now: float) -> tuple[float, float]:
        """精确还原松手瞬间（最后 ~25ms）的真实手速，重甩直出全速。"""
        if len(self._drag_history) < 2:
            return 0.0, 0.0

        t1, x1, y1 = self._drag_history[-1]
        pause = max(0.0, now - t1)
        if pause >= 0.085:
            return 0.0, 0.0
        pause_factor = 1.0 if pause <= 0.025 else (0.085 - pause) / 0.060

        anchor = None
        for sample in reversed(self._drag_history):
            dt = t1 - sample[0]
            if dt >= 0.025:
                anchor = sample
                break
        if anchor is None:
            anchor = self._drag_history[0]

        t0, x0, y0 = anchor
        dt = t1 - t0
        if dt < 0.006:
            return 0.0, 0.0

        vx = ((x1 - x0) / dt) * pause_factor
        vy = ((y1 - y0) / dt) * pause_factor

        max_speed = 6000.0
        speed = math.hypot(vx, vy)
        if speed > max_speed:
            scale = max_speed / speed
            vx *= scale
            vy *= scale
        return vx, vy

    def _on_physics_tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last_physics_ts, 0.05)
        self._last_physics_ts = now
        if dt <= 0:
            return

        prev_x = self._pos_x
        prev_y = self._pos_y
        self._pos_x += self._vx * dt
        self._pos_y += self._vy * dt

        screen = (
            QApplication.screenAt(
                QPoint(int(prev_x + self.width() / 2), int(prev_y + self.height() / 2))
            )
            or QApplication.primaryScreen()
        )
        bounds = screen.geometry()
        pad_x = int(self.width() * 0.14)
        pad_top = int(self.height() * 0.10)
        pad_bot = int(self.height() * 0.07)
        min_x = float(bounds.left() - pad_x)
        max_x = float(bounds.right() - self.width() + pad_x)
        min_y = float(bounds.top() - pad_top)
        max_y = float(bounds.bottom() - self.height() + pad_bot)

        restitution = 0.78
        bounced_x = False
        bounced_y = False

        # 仅在向外撞击边界时反弹；如果原本就被拖在边界外，原地反弹绝不瞬移拉回
        if self._vx < 0 and self._pos_x < min_x:
            if prev_x >= min_x:
                self._pos_x = min(max_x, min_x + (min_x - self._pos_x) * restitution)
            else:
                self._pos_x = prev_x
            self._vx = abs(self._vx) * restitution
            bounced_x = True
        elif self._vx > 0 and self._pos_x > max_x:
            if prev_x <= max_x:
                self._pos_x = max(min_x, max_x - (self._pos_x - max_x) * restitution)
            else:
                self._pos_x = prev_x
            self._vx = -abs(self._vx) * restitution
            bounced_x = True

        if self._vy < 0 and self._pos_y < min_y:
            if prev_y >= min_y:
                self._pos_y = min(max_y, min_y + (min_y - self._pos_y) * restitution)
            else:
                self._pos_y = prev_y
            self._vy = abs(self._vy) * restitution
            bounced_y = True
        elif self._vy > 0 and self._pos_y > max_y:
            if prev_y <= max_y:
                self._pos_y = max(min_y, max_y - (self._pos_y - max_y) * restitution)
            else:
                self._pos_y = prev_y
            self._vy = -abs(self._vy) * restitution
            bounced_y = True

        if bounced_x:
            self._bounce_squash = 0.18
        elif bounced_y:
            self._bounce_squash = -0.18

        # 从松手瞬间的真实速度开始平滑减速（用户偏好的 1.6 阻尼）
        decay = math.exp(-1.6 * dt)
        self._vx *= decay
        self._vy *= decay

        self.move(int(round(self._pos_x)), int(round(self._pos_y)))

        if math.hypot(self._vx, self._vy) < 12.0:
            self._stop_inertia()

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        # Ctrl + 滚轮缩放桌宠大小（借鉴 Hagemi）
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 12 if event.angleDelta().y() > 0 else -12
            new_size = max(
                self.config.pet_min_size_px,
                min(self.config.pet_max_size_px, self._pet_size + delta),
            )
            if new_size != self._pet_size:
                center = self.geometry().center()
                self._pet_size = new_size
                self.setFixedSize(new_size, new_size)
                self.move(center.x() - new_size // 2, center.y() - new_size // 2)
                self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._stop_inertia()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._dragging = False
            self._last_drag_global_x = float(event.globalPosition().x())
            self.director.reset_shake()
            self._drag_history.clear()
            pos = self.pos()
            self._drag_history.append((time.perf_counter(), float(pos.x()), float(pos.y())))
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            if not self._dragging and (new_pos - self.pos()).manhattanLength() > 4:
                self._dragging = True
                self._override_pose("scared", 1200)
                if random.random() < 0.45:
                    self.bubble.show_message(pick_line("grab"), self, duration_ms=3000)

            gx = float(event.globalPosition().x())
            dx = gx - self._last_drag_global_x
            self._last_drag_global_x = gx
            if self._dragging:
                self.director.feed_drag_delta(dx)
                self._tilt_deg = max(-14.0, min(14.0, dx * 0.45))

            self.move(new_pos)
            self._drag_history.append((time.perf_counter(), float(new_pos.x()), float(new_pos.y())))
            if self.bubble.isVisible():
                self.bubble.hide()
        else:
            # 未按下且非休眠时，在头顶轻轻来回移动鼠标 = 摸摸头（借鉴 Hagemi）
            local_y = event.position().y()
            if not self.act_sleep.isChecked() and local_y < self.height() * 0.46:
                reaction = self.director.on_rub_head(event.position().x(), local_y)
                if reaction:
                    self._apply_reaction(reaction)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging = self._dragging
            drag_offset = self._drag_offset
            self._drag_offset = None
            self._dragging = False
            if was_dragging:
                now = time.perf_counter()
                if drag_offset is not None:
                    rel_pos = event.globalPosition().toPoint() - drag_offset
                    if rel_pos != self.pos():
                        self.move(rel_pos)
                        self._drag_history.append((now, float(rel_pos.x()), float(rel_pos.y())))

                shaken = self.director.consume_shaken()
                vx, vy = self._compute_release_velocity(now)
                speed = math.hypot(vx, vy)

                if shaken is not None:
                    self._apply_reaction(shaken)
                    if speed >= 150.0:
                        self._launch_inertia(vx * 0.6, vy * 0.6, now)
                elif speed >= 150.0:
                    if speed > 1000.0:
                        self._override_pose("scared", 900)
                    self._launch_inertia(vx, vy, now)
            else:
                if self.act_sleep.isChecked():
                    self.act_sleep.setChecked(False)
                else:
                    in_head = event.position().y() < self.height() * 0.46
                    reaction = self.director.on_poke(in_head=in_head)
                    if reaction:
                        self._apply_reaction(reaction)
            self._drag_history.clear()
        super().mouseReleaseEvent(event)

    def _launch_inertia(self, vx: float, vy: float, now: float) -> None:
        pos = self.pos()
        self._pos_x = float(pos.x())
        self._pos_y = float(pos.y())
        self._vx = vx
        self._vy = vy
        self._last_physics_ts = now
        self._physics_timer.start()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        # 双击不再弹出对话面板，按普通点击处理，方便连续戳戳/摸头互动
        self.mousePressEvent(event)

    def _show_context_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #192623; color: #E8F5EF; border: 1px solid #355C50; padding: 4px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 4px; }"
            "QMenu::item:selected { background: #2D6B58; }"
        )
        act_chat = menu.addAction("💬 打开对话 / 记忆本")
        act_pat = menu.addAction("🤚 摸摸藿藿的头")
        act_ward = menu.addAction("🧿 请藿藿贴张镇邪符")
        act_peek = menu.addAction("📜 立即举符纸看屏")
        act_voice_once = menu.addAction(
            "⏹ 结束当前语音输入" if self.voice.mode == "push_once" else "🎤 语音说一句"
        )
        act_cont_voice = menu.addAction(
            "🔇 关闭持续聆听模式" if self.act_cont_voice.isChecked() else "🎙️ 开启持续聆听模式"
        )
        act_auto = menu.addAction(
            "⏸️ 暂停自动看屏" if self.act_auto.isChecked() else "▶️ 开启自动看屏"
        )
        act_sleep = menu.addAction(
            f"☀️ 唤醒 {self.config.pet_name}" if self.act_sleep.isChecked() else "💤 休眠打盹"
        )
        menu.addSeparator()
        act_quit = menu.addAction("退出桌宠")

        chosen = menu.exec(QCursor.pos())
        if chosen == act_chat:
            self.open_chat_dialog()
        elif chosen == act_pat:
            self._pat_head_action()
        elif chosen == act_ward:
            self._ward_charm_action()
        elif chosen == act_peek:
            self.trigger_peek_now()
        elif chosen == act_voice_once:
            self._toggle_voice_once()
        elif chosen == act_cont_voice:
            self._toggle_continuous_voice(not self.act_cont_voice.isChecked())
        elif chosen == act_auto:
            self._toggle_auto_observe(not self.act_auto.isChecked())
        elif chosen == act_sleep:
            self.act_sleep.setChecked(not self.act_sleep.isChecked())
        elif chosen == act_quit:
            self.quit_app()

    # --- 动画更新、姿势过渡、手势形变与粒子绘制 ---
    def _on_anim_tick(self) -> None:
        now = time.monotonic()
        dt = min(now - self._last_anim_ts, 0.08)
        self._last_anim_ts = now
        self._tick += 1

        self.director.decay_mood(dt)
        # 仅在完全空闲且未休眠、未拖拽、未聊天、无气泡遮挡时偶尔触发原作风小剧场
        if (
            self._base_state == "idle"
            and self._override_state is None
            and not self._dragging
            and not self._physics_timer.isActive()
            and not self.act_sleep.isChecked()
            and not self.bubble.isVisible()
            and not (self._active_chat_worker and self._active_chat_worker.isRunning())
        ):
            vignette = self.director.check_idle_vignette(now)
            if vignette is not None:
                self._apply_reaction(vignette, speak=True)
        self._sync_pose_transition()

        if abs(self._bounce_squash) > 0.005:
            self._bounce_squash *= 0.74
        else:
            self._bounce_squash = 0.0

        # 飞行/拖动倾斜回正
        if self._physics_timer.isActive():
            target_tilt = max(-16.0, min(16.0, self._vx * 0.008))
            self._tilt_deg += (target_tilt - self._tilt_deg) * min(1.0, dt * 10.0)
        elif not self._dragging:
            self._tilt_deg *= max(0.0, 1.0 - dt * 9.0)

        # 更新粒子
        if self._particles:
            alive: list[Particle] = []
            for pt in self._particles:
                age = now - pt.born
                if age < pt.life:
                    pt.x += pt.vx * dt
                    pt.y += pt.vy * dt
                    if pt.kind == "sweat":
                        pt.vy += 120.0 * dt
                    alive.append(pt)
            self._particles = alive

        self.update()

    def _compute_gesture_offsets(self, now: float) -> tuple[float, float, float, float]:
        """返回 (shift_x, shift_y, rot_deg, extra_squash)。"""
        if not self._gesture_name or self._gesture_ms <= 0:
            return 0.0, 0.0, 0.0, 0.0
        p = (now - self._gesture_start) / (self._gesture_ms / 1000.0)
        if p >= 1.0:
            self._gesture_name = ""
            return 0.0, 0.0, 0.0, 0.0

        hump = math.sin(math.pi * p)
        if self._gesture_name == "hop":
            return 0.0, -14.0 * hump, 0.0, 0.04 * hump
        if self._gesture_name == "recoil":
            return -4.0 * hump, -3.0 * hump, -3.0 * hump, 0.03 * hump
        if self._gesture_name == "pop":
            return 0.0, 0.0, 0.0, 0.03 * hump
        if self._gesture_name == "tilt":
            return 0.0, 0.0, 6.5 * hump, 0.0
        if self._gesture_name == "wobble":
            return 0.0, 0.0, math.sin(p * math.pi * 2) * 8.0 * (1.0 - p), 0.0
        return 0.0, 0.0, 0.0, 0.0

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        now = time.monotonic()
        pose = self._shown_pose
        t = self._tick * 0.033

        # 稳稳站立的轻呼吸（无抖动、无上下漂浮）
        breath = math.sin(t * 2.1) * 0.012

        gx, gy, grot, gsquash = self._compute_gesture_offsets(now)
        total_squash = self._bounce_squash + gsquash

        cx = self.width() / 2.0
        pivot_y = self.height() * 0.88
        sx = (1.0 - total_squash) * (1.0 + breath * 0.6)
        sy = (1.0 + total_squash) * (1.0 - breath)

        # 底部柔和影子
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(12, 32, 26, 46)))
        sw = self.width() * 0.44
        p.drawEllipse(QRectF(cx - sw / 2, self.height() * 0.87, sw, self.height() * 0.075))

        p.save()
        p.translate(cx + gx, pivot_y + gy)
        p.rotate(self._tilt_deg + grot)
        p.scale(sx, sy)
        p.translate(-cx, -pivot_y)

        if self.sprites.has_sprites:
            dpr = self.devicePixelRatioF()
            sprite_px = int(self.width() * 0.94)
            dx = (self.width() - sprite_px) // 2
            dy = (self.height() - sprite_px) // 2

            # 260ms smoothstep 柔和交叉淡入淡出 + 轻微缩放过渡
            raw_f = min(1.0, (now - self._fade_start) / 0.26) if self._prev_pose else 1.0
            fade = raw_f * raw_f * (3.0 - 2.0 * raw_f)
            if raw_f < 1.0 and self._prev_pose:
                prev_pix = self.sprites.get(self._prev_pose, sprite_px, dpr=dpr)
                if prev_pix:
                    old_scale = 1.0 - 0.03 * fade
                    p.save()
                    p.translate(cx, pivot_y)
                    p.scale(old_scale, old_scale)
                    p.translate(-cx, -pivot_y)
                    p.setOpacity(1.0 - fade)
                    p.drawPixmap(dx, dy, prev_pix)
                    p.restore()
            cur_pix = self.sprites.get(pose, sprite_px, dpr=dpr)
            if cur_pix:
                new_scale = 0.96 + 0.04 * fade if raw_f < 1.0 else 1.0
                p.save()
                p.translate(cx, pivot_y)
                p.scale(new_scale, new_scale)
                p.translate(-cx, -pivot_y)
                p.setOpacity(fade)
                p.drawPixmap(dx, dy, cur_pix)
                p.restore()
            p.setOpacity(1.0)
        else:
            self._paint_fallback_huohuo(p, pose, t)

        p.restore()

        # 绘制浮动粒子特效（爱心 / 星星 / 汗滴 / 气鼓鼓小蒸汽 / 迷你黄符纸）
        self._paint_particles(p, now)

        # 语音聆听状态脉冲光环指示器（持续聆听/收音时右上角轻柔提示）
        if self._voice_listening:
            ix = self.width() - 22.0
            iy = 20.0
            pulse = 1.0 + self._voice_level * 0.9 + 0.15 * math.sin(t * 5.0)
            p.setPen(Qt.PenStyle.NoPen)
            ring_color = (
                QColor(235, 92, 110, 75)
                if self.voice.mode == "push_once"
                else QColor(62, 224, 168, 75)
            )
            core_color = (
                QColor("#E85D70")
                if self.voice.mode == "push_once"
                else QColor("#36D9A0")
            )
            r_outer = 7.0 * pulse
            p.setBrush(QBrush(ring_color))
            p.drawEllipse(QRectF(ix - r_outer, iy - r_outer, r_outer * 2, r_outer * 2))
            p.setBrush(QBrush(core_color))
            p.drawEllipse(QRectF(ix - 4.5, iy - 4.5, 9.0, 9.0))

        # 休眠 Zzz
        if pose == "sleep":
            p.setPen(QPen(QColor("#7CE8BE")))
            drift = (self._tick % 45) * 0.35
            p.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
            p.drawText(int(cx + self.width() * 0.18), int(self.height() * 0.24 - drift), "Z")
            p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            p.drawText(int(cx + self.width() * 0.27), int(self.height() * 0.17 - drift * 0.7), "z")

        p.end()

    def _paint_particles(self, p: QPainter, now: float) -> None:
        for pt in self._particles:
            alpha = max(0.0, 1.0 - (now - pt.born) / pt.life)
            p.setOpacity(alpha)
            if pt.kind == "hearts":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor("#FF7A9C")))
                p.setFont(QFont("Segoe UI Emoji", int(pt.size)))
                p.drawText(int(pt.x), int(pt.y), "♥")
            elif pt.kind == "sparkles":
                p.setPen(QPen(QColor("#FFE57F"), 1.5))
                p.setFont(QFont("Segoe UI Symbol", int(pt.size)))
                p.drawText(int(pt.x), int(pt.y), "✦")
            elif pt.kind == "sweat":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor("#69D2FF")))
                p.drawEllipse(QRectF(pt.x, pt.y, pt.size * 0.55, pt.size * 0.85))
            elif pt.kind == "steam":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor(255, 130, 145, 210)))
                p.drawEllipse(QRectF(pt.x, pt.y, pt.size * 0.9, pt.size * 0.85))
            elif pt.kind == "talisman":
                # 迷你十王司黄符纸（带朱砂红符纹）
                tw = pt.size * 0.72
                th = pt.size * 1.15
                p.setPen(QPen(QColor("#8C6239"), 1.2))
                p.setBrush(QBrush(QColor("#F9E18B")))
                p.drawRoundedRect(QRectF(pt.x, pt.y, tw, th), 2, 2)
                p.setPen(QPen(QColor("#D1493F"), 1.3))
                cx_t = pt.x + tw * 0.5
                p.drawLine(int(cx_t), int(pt.y + th * 0.22), int(cx_t), int(pt.y + th * 0.78))
                p.drawLine(
                    int(pt.x + tw * 0.26),
                    int(pt.y + th * 0.42),
                    int(pt.x + tw * 0.74),
                    int(pt.y + th * 0.42),
                )
        p.setOpacity(1.0)

    def _paint_fallback_huohuo(self, p: QPainter, pose: str, t: float) -> None:
        """若 assets/huohuo/*.png 尚未生成时的矢量 Q 版藿藿保底绘制。"""
        cx = self.width() / 2.0
        cy = self.height() * 0.54
        r = self.width() * 0.26

        outline = QPen(QColor("#2F483B"), 2.8)
        p.setPen(outline)
        # 狐耳
        p.setBrush(QBrush(QColor("#9AD7B4")))
        for side in (-1, 1):
            ear = QPainterPath()
            ear.moveTo(cx + side * r * 0.85, cy - r * 0.45)
            ear.lineTo(cx + side * r * 0.72, cy - r * 1.32)
            ear.lineTo(cx + side * r * 0.22, cy - r * 0.85)
            ear.closeSubpath()
            p.drawPath(ear)

        # 脸与头发
        p.setBrush(QBrush(QColor("#FFF3E8")))
        p.drawEllipse(QRectF(cx - r, cy - r * 0.9, r * 2, r * 1.85))
        # 判官帽
        p.setBrush(QBrush(QColor("#234239")))
        p.drawRoundedRect(QRectF(cx - r * 0.55, cy - r * 1.25, r * 1.1, r * 0.42), 8, 8)
        # 符纸
        p.setBrush(QBrush(QColor("#F7DF84")))
        p.drawRect(QRectF(cx + r * 0.32, cy - r * 0.95, r * 0.26, r * 0.45))

    def quit_app(self) -> None:
        self._stop_inertia()
        self._ambient_timer.stop()
        self.voice.stop()
        self.voice.wait(1500)
        self.observer.stop()
        self.observer.wait(1500)
        self.client.close()
        self.tray.hide()
        self.bubble.close()
        self.chat_dialog.close()
        QApplication.quit()
