"""PySide6 透明桌宠悬浮窗、聊天气泡与记忆管理面板。"""

from __future__ import annotations

from collections import deque
import math
import random
import time
from typing import Optional

import psutil
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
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

from config import PetConfig
from memory_store import MemoryStore
from observer import ChatWorker, ScreenObserverWorker
from ollama_client import OllamaPetClient


def create_pet_tray_icon() -> QIcon:
    """动态绘制一个可爱的托盘小图标，无需外部图片资源。"""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#3D354B"), 3))
    p.setBrush(QBrush(QColor("#FFF6EB")))
    # 耳朵
    ear_l = QPainterPath()
    ear_l.moveTo(14, 26)
    ear_l.lineTo(18, 8)
    ear_l.lineTo(30, 18)
    ear_l.closeSubpath()
    p.drawPath(ear_l)
    ear_r = QPainterPath()
    ear_r.moveTo(50, 26)
    ear_r.lineTo(46, 8)
    ear_r.lineTo(34, 18)
    ear_r.closeSubpath()
    p.drawPath(ear_r)
    # 脸
    p.drawEllipse(10, 14, 44, 42)
    # 眼睛
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor("#2F273D")))
    p.drawEllipse(22, 30, 6, 8)
    p.drawEllipse(36, 30, 6, 8)
    # 腮红
    p.setBrush(QBrush(QColor(255, 150, 165, 160)))
    p.drawEllipse(15, 38, 8, 5)
    p.drawEllipse(41, 38, 8, 5)
    p.end()
    return QIcon(pix)


class SpeechBubble(QWidget):
    """桌宠头顶悬浮的圆角聊天气泡，支持自动淡出与点击打开对话。"""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMaximumWidth(280)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 14)

        self._label = QLabel("")
        self._label.setWordWrap(True)
        self._label.setFont(QFont("Microsoft YaHei UI", 9))
        self._label.setStyleSheet("color: #24212B; background: transparent;")
        layout.addWidget(self._label)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, anchor_pet: QWidget, duration_ms: int = 9000) -> None:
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
        y = pet_geo.top() - self.height() - 6
        if y < screen_geo.top() + 8:
            y = pet_geo.bottom() + 6
        x = max(screen_geo.left() + 8, min(x, screen_geo.right() - self.width() - 8))

        self.move(x, y)
        self.show()
        self.raise_()
        # 文本越长显示稍久一些
        auto_ms = max(duration_ms, min(16000, len(clean) * 260))
        self._hide_timer.start(auto_ms)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.hide()
        self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(2, 2, self.width() - 4, self.height() - 8)
        p.setPen(QPen(QColor("#D6C9E8"), 1.6))
        p.setBrush(QBrush(QColor(255, 253, 249, 245)))
        p.drawRoundedRect(rect, 14, 14)

        # 底部小三角指示
        cx = self.width() / 2.0
        tip = QPainterPath()
        tip.moveTo(cx - 7, self.height() - 6)
        tip.lineTo(cx, self.height() - 1)
        tip.lineTo(cx + 7, self.height() - 6)
        tip.closeSubpath()
        p.fillPath(tip, QColor(255, 253, 249, 245))
        p.end()


class ChatMemoryDialog(QDialog):
    """对话窗口 + 记忆本管理抽屉。"""

    send_requested = Signal(str, bool)  # text, force_vision
    manual_observe_requested = Signal()
    auto_observe_toggled = Signal(bool)

    def __init__(
        self,
        config: PetConfig,
        memory: MemoryStore,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.memory = memory

        self.setWindowTitle(f"{config.pet_name} · 对话与记忆本")
        self.setWindowIcon(create_pet_tray_icon())
        self.resize(500, 560)
        self.setStyleSheet(
            """
            QDialog { background-color: #181A22; color: #ECECF2; font-family: 'Microsoft YaHei UI'; }
            QTabWidget::pane { border: 1px solid #2D3142; border-radius: 8px; background: #1F222D; }
            QTabBar::tab { background: #242836; color: #B4B8CC; padding: 8px 18px; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 4px; }
            QTabBar::tab:selected { background: #363C54; color: #FFFFFF; font-weight: bold; }
            QTextBrowser { background: #161820; border: 1px solid #2C3040; border-radius: 8px; padding: 8px; color: #E8EAF2; font-size: 13px; }
            QLineEdit { background: #15171F; border: 1px solid #353B52; border-radius: 8px; padding: 8px 10px; color: #FFFFFF; font-size: 13px; }
            QLineEdit:focus { border-color: #7C9CFF; }
            QPushButton { background: #3B4978; color: #FFFFFF; border: none; border-radius: 8px; padding: 7px 14px; font-size: 12px; }
            QPushButton:hover { background: #4C5E99; }
            QPushButton:disabled { background: #2A2E3D; color: #757B94; }
            QPushButton#visionBtn { background: #6A4C93; }
            QPushButton#visionBtn:hover { background: #7D5CAE; }
            QPushButton#dangerBtn { background: #7A303E; }
            QPushButton#dangerBtn:hover { background: #963B4C; }
            QListWidget { background: #161820; border: 1px solid #2C3040; border-radius: 8px; color: #E2E5F0; font-size: 12px; }
            QListWidget::item { padding: 6px; border-bottom: 1px solid #242838; }
            QLabel#statusBar { color: #9DA4BE; font-size: 12px; }
            QCheckBox { color: #CFD4E6; font-size: 12px; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)

        # 顶部状态栏
        top_row = QHBoxLayout()
        self.status_label = QLabel("正在连接本地千问模型...")
        self.status_label.setObjectName("statusBar")
        self.status_label.setWordWrap(True)
        top_row.addWidget(self.status_label, 1)

        self.auto_obs_cb = QCheckBox("自动看屏")
        self.auto_obs_cb.setChecked(True)
        self.auto_obs_cb.toggled.connect(self.auto_observe_toggled.emit)
        top_row.addWidget(self.auto_obs_cb)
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

        self.peek_btn = QPushButton("📸 看一眼并记住")
        self.peek_btn.clicked.connect(self.manual_observe_requested.emit)
        opt_row.addWidget(self.peek_btn)
        chat_layout.addLayout(opt_row)

        input_row = QHBoxLayout()
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText(
            f"和 {self.config.pet_name} 聊聊吧…（说“记住我喜欢…”可写入长期记忆）"
        )
        self.input_box.returnPressed.connect(lambda: self._emit_send(force_vision=False))
        input_row.addWidget(self.input_box, 1)

        self.send_btn = QPushButton("发送")
        self.send_btn.clicked.connect(lambda: self._emit_send(force_vision=False))
        input_row.addWidget(self.send_btn)

        self.send_vision_btn = QPushButton("👀 带图发")
        self.send_vision_btn.setObjectName("visionBtn")
        self.send_vision_btn.setToolTip("附带当前实时截屏让千问看一眼再回答（约25秒）")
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
        self.facts_list.setMaximumHeight(96)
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
        self.apps_list.setMaximumHeight(92)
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
        color = "#9EC5FF" if is_user else "#FFD29D"
        tag_html = (
            f" <span style='color:#8E96B8; font-size:11px;'>[{tag}]</span>"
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
            f"<span style='color:#ECEEF5;'>{safe}</span>"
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
                f"嗨！我是 {self.config.pet_name}～我会悄悄记住你在屏幕上看了什么，双击我随时聊天，点“👀 带图发”我就会现看一眼屏幕哦！",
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
            "确定要清空全部屏幕观察记录吗？（长期事实与聊天记录会保留）",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.memory.clear_observations()
            self.refresh_memory_lists()


class DesktopPetWindow(QWidget):
    """置顶透明无边框桌面宠物主窗体。"""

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

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(148, 148)

        # 动画状态
        self._state = "idle"  # idle | watching | thinking | happy | sleep
        self._tick = 0
        self._blink_frames = 0
        self._next_blink_in = 70
        self._drag_offset: Optional[QPoint] = None
        self._dragging = False
        self._drag_history: deque[tuple[float, float, float]] = deque(maxlen=48)
        self._pos_x: float = 0.0
        self._pos_y: float = 0.0
        self._vx: float = 0.0
        self._vy: float = 0.0
        self._last_physics_ts: float = 0.0
        self._bounce_squash: float = 0.0  # >0 水平挤压, <0 垂直挤压
        self._active_chat_worker: Optional[ChatWorker] = None

        # 气泡与对话抽屉
        self.bubble = SpeechBubble()
        self.bubble.clicked.connect(self.open_chat_dialog)

        self.chat_dialog = ChatMemoryDialog(config, memory)
        self.chat_dialog.send_requested.connect(self._handle_user_chat)
        self.chat_dialog.manual_observe_requested.connect(self.trigger_peek_now)
        self.chat_dialog.auto_observe_toggled.connect(self._toggle_auto_observe)

        # 后台观察线程
        self.observer = ScreenObserverWorker(config, client, memory)
        self.observer.state_changed.connect(self._on_observer_state)
        self.observer.status_text_changed.connect(self.chat_dialog.set_status)
        self.observer.observation_saved.connect(self._on_observation_saved)
        self.observer.proactive_comment.connect(self._on_proactive_comment)

        # 动画帧定时器 (~25 FPS，极低 CPU 占用)
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self._anim_timer.start(40)

        # 惯性物理定时器 (~83 FPS，仅在松手滑行时运行，静止时零开销)
        self._physics_timer = QTimer(self)
        self._physics_timer.setInterval(12)
        self._physics_timer.timeout.connect(self._on_physics_tick)

        # 开心表情恢复定时器
        self._mood_reset_timer = QTimer(self)
        self._mood_reset_timer.setSingleShot(True)
        self._mood_reset_timer.timeout.connect(self._reset_happy_state)

        # 放在主屏幕右下角舒适位置
        screen_geo = QApplication.primaryScreen().availableGeometry()
        self.move(screen_geo.right() - self.width() - 36, screen_geo.bottom() - self.height() - 36)

        self._setup_tray()
        self._check_health_and_start()

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(create_pet_tray_icon(), self)
        self.tray.setToolTip(f"{self.config.pet_name} - 本地千问视觉桌宠")

        menu = QMenu()
        act_chat = QAction("💬 打开对话与记忆本", self)
        act_chat.triggered.connect(self.open_chat_dialog)
        menu.addAction(act_chat)

        act_peek = QAction("👀 立即看一眼屏幕", self)
        act_peek.triggered.connect(self.trigger_peek_now)
        menu.addAction(act_peek)

        self.act_auto = QAction("👁️ 自动看屏（每45秒变化触发）", self)
        self.act_auto.setCheckable(True)
        self.act_auto.setChecked(True)
        self.act_auto.toggled.connect(self._toggle_auto_observe)
        menu.addAction(self.act_auto)

        self.act_sleep = QAction("💤 休眠模式", self)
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
        if ok:
            self.bubble.show_message(
                f"你好呀！我是{self.config.pet_name}～双击我聊天，右键打开菜单！",
                self,
                duration_ms=7000,
            )
            self.observer.start()
        else:
            self.bubble.show_message(
                f"提醒：{msg}（请确认 Ollama 已启动）",
                self,
                duration_ms=11000,
            )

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
        self.bubble.show_message("让我看一眼屏幕（约20~30秒）...", self, duration_ms=6000)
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
        if sleeping:
            self._set_state("sleep")
            self.bubble.show_message("晚安，我去打个盹儿 Zzz", self, duration_ms=4000)
        else:
            self._set_state("idle")
            self.bubble.show_message("伸个懒腰，我醒啦！", self, duration_ms=4000)

    def _set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def _reset_happy_state(self) -> None:
        if self._state == "happy":
            self._set_state("sleep" if self.act_sleep.isChecked() else "idle")

    def _on_observer_state(self, state: str) -> None:
        if self._active_chat_worker and self._active_chat_worker.isRunning():
            return
        self._set_state(state)

    def _on_observation_saved(self, summary: str, comment: str, elapsed: float) -> None:
        if self.chat_dialog.isVisible():
            self.chat_dialog.refresh_memory_lists()

    def _on_proactive_comment(self, text: str) -> None:
        self._set_state("happy")
        self._mood_reset_timer.start(4500)
        self.bubble.show_message(text, self, duration_ms=9500)

    def _handle_user_chat(self, user_text: str, use_vision: bool) -> None:
        if self._active_chat_worker and self._active_chat_worker.isRunning():
            return
        self.chat_dialog.set_busy(True)
        self._set_state("watching" if use_vision else "thinking")
        hint = "正在看屏幕思考回复（约25秒）..." if use_vision else "正在翻记忆思考回复..."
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

    def _on_chat_reply(self, content: str, elapsed: float, used_vision: bool) -> None:
        self.chat_dialog.set_busy(False)
        tag = f"{'👀 看屏' if used_vision else '⚡ 记忆'} · {elapsed:.1f}s"
        self.chat_dialog.append_chat_line(self.config.pet_name, content, tag=tag)
        self.chat_dialog.set_status(f"回复完成（{elapsed:.1f}s）")
        self.chat_dialog.refresh_memory_lists()

        self._set_state("happy")
        self._mood_reset_timer.start(5000)
        self.bubble.show_message(content, self, duration_ms=10000)

    def _on_chat_error(self, err: str) -> None:
        self.chat_dialog.set_busy(False)
        self.chat_dialog.append_chat_line("系统", f"调用 Ollama 失败：{err}")
        self.chat_dialog.set_status("推理出错，请检查 Ollama 是否运行")
        self._set_state("idle")

    # --- 鼠标拖拽、惯性滑行、边缘反弹、双击、右键菜单 ---
    def _stop_inertia(self) -> None:
        self._vx = 0.0
        self._vy = 0.0
        if self._physics_timer.isActive():
            self._physics_timer.stop()

    def _compute_release_velocity(self, now: float) -> tuple[float, float]:
        """精确还原松手瞬间（最后 ~25ms）的真实手速，不做多余折损，重甩直出全速。"""
        if len(self._drag_history) < 2:
            return 0.0, 0.0

        t1, x1, y1 = self._drag_history[-1]
        pause = max(0.0, now - t1)
        if pause >= 0.085:
            return 0.0, 0.0
        # 正常松手按键抬起通常有 0~25ms 间隔，此区间 100% 保留原速；停顿 25~85ms 平滑过渡到 0
        pause_factor = 1.0 if pause <= 0.025 else (0.085 - pause) / 0.060

        # 从最后一次移动往回找约 25~45ms 的基准点，避免 1ms 单帧像素抖动，同时不拖慢重甩瞬时速度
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

        # 仅做极高安全上限防极端除零尖峰，绝不压低正常重甩速度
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

        self._pos_x += self._vx * dt
        self._pos_y += self._vy * dt

        screen = (
            QApplication.screenAt(QPoint(int(self._pos_x + self.width() / 2), int(self._pos_y + self.height() / 2)))
            or QApplication.primaryScreen()
        )
        bounds = screen.availableGeometry()
        # 扣除画布四周透明留白，让桌宠身体贴近屏幕边缘/任务栏时再反弹
        min_x = float(bounds.left() - 24)
        max_x = float(bounds.right() - self.width() + 24)
        min_y = float(bounds.top() - 24)
        max_y = float(bounds.bottom() - self.height() + 14)

        restitution = 0.78
        bounced_x = False
        bounced_y = False

        if self._pos_x < min_x:
            self._pos_x = min_x + (min_x - self._pos_x) * restitution
            self._vx = abs(self._vx) * restitution
            bounced_x = True
        elif self._pos_x > max_x:
            self._pos_x = max_x - (self._pos_x - max_x) * restitution
            self._vx = -abs(self._vx) * restitution
            bounced_x = True

        if self._pos_y < min_y:
            self._pos_y = min_y + (min_y - self._pos_y) * restitution
            self._vy = abs(self._vy) * restitution
            bounced_y = True
        elif self._pos_y > max_y:
            self._pos_y = max_y - (self._pos_y - max_y) * restitution
            self._vy = -abs(self._vy) * restitution
            bounced_y = True

        # 防止超高速单帧越界穿出
        self._pos_x = max(min_x, min(max_x, self._pos_x))
        self._pos_y = max(min_y, min(max_y, self._pos_y))

        if bounced_x:
            self._bounce_squash = 0.20
        elif bounced_y:
            self._bounce_squash = -0.20

        # 从松手瞬间的真实速度开始平滑减速
        decay = math.exp(-1.6 * dt)
        self._vx *= decay
        self._vy *= decay

        self.move(int(round(self._pos_x)), int(round(self._pos_y)))

        if math.hypot(self._vx, self._vy) < 12.0:
            self._stop_inertia()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._stop_inertia()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._dragging = False
            self._drag_history.clear()
            pos = self.pos()
            self._drag_history.append((time.perf_counter(), float(pos.x()), float(pos.y())))
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            if (new_pos - self.pos()).manhattanLength() > 4:
                self._dragging = True
            self.move(new_pos)
            self._drag_history.append((time.perf_counter(), float(new_pos.x()), float(new_pos.y())))
            if self.bubble.isVisible():
                self.bubble.hide()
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
                vx, vy = self._compute_release_velocity(now)
                if math.hypot(vx, vy) >= 45.0:
                    pos = self.pos()
                    self._pos_x = float(pos.x())
                    self._pos_y = float(pos.y())
                    self._vx = vx
                    self._vy = vy
                    self._last_physics_ts = now
                    self._physics_timer.start()
            elif self._state == "idle":
                self._set_state("happy")
                self._mood_reset_timer.start(1600)
                lines = [
                    "戳我干嘛呀～双击我可以聊天哦！",
                    "我在陪你呢，有啥想聊的吗？",
                    "右键可以让我马上看一眼屏幕喔！",
                ]
                self.bubble.show_message(random.choice(lines), self, duration_ms=4000)
            self._drag_history.clear()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_chat_dialog()
        super().mouseDoubleClickEvent(event)

    def _show_context_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #222532; color: #F0F2FA; border: 1px solid #3C4259; padding: 4px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 4px; }"
            "QMenu::item:selected { background: #3D4B7A; }"
        )
        act_chat = menu.addAction("💬 打开对话 / 记忆本")
        act_peek = menu.addAction("👀 立即看一眼屏幕")
        act_auto = menu.addAction(
            "⏸️ 暂停自动看屏" if self.act_auto.isChecked() else "▶️ 开启自动看屏"
        )
        act_sleep = menu.addAction(
            f"☀️ 唤醒 {self.config.pet_name}" if self.act_sleep.isChecked() else "💤 休眠模式"
        )
        menu.addSeparator()
        act_quit = menu.addAction("退出桌宠")

        chosen = menu.exec(QCursor.pos())
        if chosen == act_chat:
            self.open_chat_dialog()
        elif chosen == act_peek:
            self.trigger_peek_now()
        elif chosen == act_auto:
            self._toggle_auto_observe(not self.act_auto.isChecked())
        elif chosen == act_sleep:
            self.act_sleep.setChecked(not self.act_sleep.isChecked())
        elif chosen == act_quit:
            self.quit_app()

    # --- 动画与矢量绘制 ---
    def _on_anim_tick(self) -> None:
        self._tick += 1
        if abs(self._bounce_squash) > 0.005:
            self._bounce_squash *= 0.72
        else:
            self._bounce_squash = 0.0
        if self._blink_frames > 0:
            self._blink_frames -= 1
        else:
            self._next_blink_in -= 1
            if self._next_blink_in <= 0:
                self._blink_frames = 4
                self._next_blink_in = random.randint(65, 140)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        bob = math.sin(self._tick * 0.12) * (1.8 if self._state == "sleep" else 4.0)
        cx = self.width() / 2.0
        cy = 82.0 + bob

        # 撞边回弹时的轻微 Q 弹挤压形变
        if self._bounce_squash != 0.0:
            sx = 1.0 - self._bounce_squash
            sy = 1.0 + self._bounce_squash
            p.translate(cx, cy)
            p.scale(sx, sy)
            p.translate(-cx, -cy)

        # 底部柔和阴影
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(20, 18, 35, 48)))
        shadow_w = 68 - bob * 1.4
        p.drawEllipse(QRectF(cx - shadow_w / 2, 128, shadow_w, 12))

        outline = QPen(QColor("#3E354E"), 3.0)
        outline.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(outline)

        # 耳朵
        body_color = QColor("#FFF7EE")
        if self._state == "watching":
            body_color = QColor("#F2FAFF")
        elif self._state == "sleep":
            body_color = QColor("#F3EFF8")

        p.setBrush(QBrush(body_color))
        ear_l = QPainterPath()
        ear_l.moveTo(cx - 38, cy - 16)
        ear_l.lineTo(cx - 32, cy - 52)
        ear_l.lineTo(cx - 10, cy - 34)
        ear_l.closeSubpath()
        p.drawPath(ear_l)

        ear_r = QPainterPath()
        ear_r.moveTo(cx + 38, cy - 16)
        ear_r.lineTo(cx + 32, cy - 52)
        ear_r.lineTo(cx + 10, cy - 34)
        ear_r.closeSubpath()
        p.drawPath(ear_r)

        # 内耳粉色
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#FFBAC7")))
        in_l = QPainterPath()
        in_l.moveTo(cx - 32, cy - 22)
        in_l.lineTo(cx - 29, cy - 42)
        in_l.lineTo(cx - 16, cy - 31)
        in_l.closeSubpath()
        p.drawPath(in_l)

        in_r = QPainterPath()
        in_r.moveTo(cx + 32, cy - 22)
        in_r.lineTo(cx + 29, cy - 42)
        in_r.lineTo(cx + 16, cy - 31)
        in_r.closeSubpath()
        p.drawPath(in_r)

        # 圆滚滚身体
        p.setPen(outline)
        p.setBrush(QBrush(body_color))
        p.drawEllipse(QRectF(cx - 44, cy - 38, 88, 78))

        # 腮红
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(255, 146, 168, 130)))
        p.drawEllipse(QRectF(cx - 34, cy + 4, 15, 9))
        p.drawEllipse(QRectF(cx + 19, cy + 4, 15, 9))

        # 眼睛
        eye_pen = QPen(QColor("#2F273D"), 3.0)
        eye_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        if self._state == "sleep":
            p.setPen(eye_pen)
            p.drawLine(int(cx - 22), int(cy - 2), int(cx - 10), int(cy - 2))
            p.drawLine(int(cx + 10), int(cy - 2), int(cx + 22), int(cy - 2))
        elif self._state == "happy":
            p.setPen(eye_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(cx - 24, cy - 10, 14, 14), 15 * 16, 150 * 16)
            p.drawArc(QRectF(cx + 10, cy - 10, 14, 14), 15 * 16, 150 * 16)
        elif self._blink_frames > 0:
            p.setPen(eye_pen)
            p.drawLine(int(cx - 22), int(cy - 3), int(cx - 10), int(cy - 3))
            p.drawLine(int(cx + 10), int(cy - 3), int(cx + 22), int(cy - 3))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#2F273D")))
            offset_y = -3 if self._state == "thinking" else 0
            p.drawEllipse(QRectF(cx - 22, cy - 11 + offset_y, 11, 14))
            p.drawEllipse(QRectF(cx + 11, cy - 11 + offset_y, 11, 14))
            # 眼中高光
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.drawEllipse(QRectF(cx - 19, cy - 9 + offset_y, 4, 4))
            p.drawEllipse(QRectF(cx + 14, cy - 9 + offset_y, 4, 4))

        # 小猫嘴 (ω)
        mouth_pen = QPen(QColor("#4A3D5C"), 2.4)
        mouth_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(mouth_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._state == "thinking":
            p.drawEllipse(QRectF(cx - 4, cy + 7, 8, 6))
        else:
            p.drawArc(QRectF(cx - 9, cy + 4, 9, 8), 200 * 16, 160 * 16)
            p.drawArc(QRectF(cx, cy + 4, 9, 8), 180 * 16, 160 * 16)

        # 小爪子
        paw_dy = math.sin(self._tick * 0.25) * 2.5 if self._state == "happy" else 0
        p.setPen(outline)
        p.setBrush(QBrush(body_color))
        p.drawEllipse(QRectF(cx - 42, cy + 16 - paw_dy, 16, 13))
        p.drawEllipse(QRectF(cx + 26, cy + 16 + paw_dy, 16, 13))

        # 状态徽章：思考点点 / 看屏小放大镜 / 睡觉 Zzz
        if self._state == "thinking":
            for i in range(3):
                dy = math.sin(self._tick * 0.35 + i * 1.1) * 3.0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor("#7C9CFF")))
                p.drawEllipse(QRectF(cx - 16 + i * 13, 12 + dy, 7, 7))
        elif self._state == "watching":
            p.setPen(QPen(QColor("#38BDF8"), 2.8))
            p.setBrush(QBrush(QColor(56, 189, 248, 60)))
            p.drawEllipse(QRectF(cx + 24, cy - 42, 18, 18))
            p.drawLine(int(cx + 39), int(cy - 26), int(cx + 46), int(cy - 19))
        elif self._state == "sleep":
            p.setPen(QPen(QColor("#8B7EC8")))
            p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            drift = (self._tick % 40) * 0.35
            p.drawText(int(cx + 26), int(34 - drift), "Z")
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            p.drawText(int(cx + 38), int(24 - drift * 0.7), "z")

        p.end()

    def quit_app(self) -> None:
        self._stop_inertia()
        self.observer.stop()
        self.observer.wait(1500)
        self.client.close()
        self.tray.hide()
        self.bubble.close()
        self.chat_dialog.close()
        QApplication.quit()
