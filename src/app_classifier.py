"""4 层渐进式软件识别器：软件认识本 -> 常见软件字典 -> PE元数据/路径启发 -> 诚实标为未知。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from screen_probe import ActiveWindowInfo

if TYPE_CHECKING:
    from memory_store import MemoryStore


UNKNOWN_CATEGORY = "未知用途软件"

# 常见软件内置字典：process_name(小写) -> (显示名, 类别, 简介)
KNOWN_APPS: dict[str, tuple[str, str, str]] = {
    # 浏览器
    "chrome.exe": ("Chrome", "浏览器", "网页浏览/视频/资料查询"),
    "msedge.exe": ("Edge", "浏览器", "网页浏览/视频/资料查询"),
    "firefox.exe": ("Firefox", "浏览器", "网页浏览"),
    "brave.exe": ("Brave", "浏览器", "网页浏览"),
    "arc.exe": ("Arc", "浏览器", "网页浏览"),
    # 开发与 AI 工具
    "antigravity.exe": ("Antigravity", "AI开发工具", "AI编程与智能体协作IDE"),
    "code.exe": ("VS Code", "开发工具", "代码编辑器"),
    "cursor.exe": ("Cursor", "AI开发工具", "AI代码编辑器"),
    "pycharm64.exe": ("PyCharm", "开发工具", "Python集成开发环境"),
    "idea64.exe": ("IntelliJ IDEA", "开发工具", "Java/通用集成开发环境"),
    "devenv.exe": ("Visual Studio", "开发工具", "集成开发环境"),
    "windowsterminal.exe": ("Windows 终端", "开发工具", "命令行终端"),
    "powershell.exe": ("PowerShell", "开发工具", "命令行终端"),
    "cmd.exe": ("命令提示符", "开发工具", "命令行终端"),
    # 聊天社交
    "wechat.exe": ("微信", "聊天社交", "即时通讯聊天"),
    "weixin.exe": ("微信", "聊天社交", "即时通讯聊天"),
    "qq.exe": ("QQ", "聊天社交", "即时通讯聊天"),
    "discord.exe": ("Discord", "聊天社交", "语音与社区聊天"),
    "telegram.exe": ("Telegram", "聊天社交", "即时通讯聊天"),
    "feishu.exe": ("飞书", "办公聊天", "协同办公与沟通"),
    "dingtalk.exe": ("钉钉", "办公聊天", "协同办公与沟通"),
    # 影音与音乐
    "bilibili.exe": ("哔哩哔哩", "视频播放", "在线视频与番剧"),
    "potplayermini64.exe": ("PotPlayer", "视频播放", "本地视频播放器"),
    "vlc.exe": ("VLC", "视频播放", "本地视频播放器"),
    "cloudmusic.exe": ("网易云音乐", "音乐播放", "在线听歌"),
    "qqmusic.exe": ("QQ音乐", "音乐播放", "在线听歌"),
    "spotify.exe": ("Spotify", "音乐播放", "在线听歌"),
    # 办公与创作
    "winword.exe": ("Word", "办公学习", "文档编辑"),
    "excel.exe": ("Excel", "办公学习", "电子表格"),
    "powerpnt.exe": ("PowerPoint", "办公学习", "演示文稿"),
    "wps.exe": ("WPS", "办公学习", "文档表格办公"),
    "obsidian.exe": ("Obsidian", "笔记学习", "知识库与笔记"),
    "notion.exe": ("Notion", "笔记学习", "笔记与文档管理"),
    "photoshop.exe": ("Photoshop", "图像创作", "图片编辑与设计"),
    # 系统与桌面
    "explorer.exe": ("Windows 资源管理器", "系统工具", "文件浏览或桌面"),
    # 常见游戏
    "yuanshen.exe": ("原神", "游戏", "开放世界冒险游戏"),
    "genshinimpact.exe": ("原神", "游戏", "开放世界冒险游戏"),
    "starrail.exe": ("崩坏：星穹铁道", "游戏", "回合制角色扮演游戏"),
    "zenlesszonezero.exe": ("绝区零", "游戏", "动作角色扮演游戏"),
    "league of legends.exe": ("英雄联盟", "游戏", "MOBA对战游戏"),
    "cs2.exe": ("CS2", "游戏", "第一人称射击游戏"),
    "steam.exe": ("Steam", "游戏平台", "游戏商店与启动器"),
}

_GAME_PATH_HINTS = (
    "\\steamapps\\common\\",
    "\\epic games\\",
    "\\wegame\\",
    "\\riot games\\",
    "\\mihoyo\\",
    "\\hoyoverse\\",
    "\\blizzard\\",
    "\\ubisoft\\",
    "\\ea games\\",
)

_DEV_HINTS = (
    "jetbrains",
    "visual studio",
    "vscode",
    "code editor",
    "ide",
    "developer",
    "sdk",
    "compiler",
    "terminal",
    "powershell",
    "python",
    "git",
)

_MEDIA_HINTS = (
    "media player",
    "video player",
    "music player",
    "audio player",
    "播放器",
    "音乐",
    "视频",
)

_OFFICE_HINTS = (
    "office",
    "spreadsheet",
    "document",
    "word processor",
    "pdf viewer",
    "note",
    "文档",
    "笔记",
    "办公",
)


@dataclass(frozen=True)
class ResolvedAppInfo:
    process_name: str
    display_name: str
    category: str
    description: str
    source: str  # user | vision | builtin | heuristic | unknown
    is_unknown: bool
    window_title: str

    def to_prompt_line(self) -> str:
        """生成不含 .exe 后缀、清晰标明已知/未知类别的提示词描述。"""
        title_part = f" | 窗口标题：{self.window_title}" if self.window_title else ""
        if self.is_unknown:
            meta_part = f"（文件简介：{self.description}）" if self.description else ""
            return f"名称：{self.display_name}（{UNKNOWN_CATEGORY}{meta_part}）{title_part}"
        desc_part = f" - {self.description}" if self.description else ""
        return f"名称：{self.display_name}（类别：{self.category}{desc_part}）{title_part}"


def clean_display_name(process_name: str, product_name: str = "") -> str:
    """去掉生硬的 .exe 后缀，优先使用可读的产品名。"""
    if product_name and len(product_name) <= 32 and not product_name.lower().endswith(".exe"):
        return product_name
    if not process_name:
        return "桌面"
    stem = Path(process_name).stem
    return stem or process_name


def infer_from_metadata(win: ActiveWindowInfo) -> tuple[str, str, str] | None:
    """仅在高置信度时通过安装路径或 PE 文件描述推断类别；拿不准就返回 None。"""
    path_l = (win.exe_path or "").lower()
    meta_l = f"{win.file_description} {win.product_name} {win.company_name}".lower()

    if any(h in path_l for h in _GAME_PATH_HINTS):
        return ("游戏", win.file_description or win.product_name or "游戏程序", "heuristic")

    if any(h in path_l or h in meta_l for h in _DEV_HINTS):
        return ("开发工具", win.file_description or win.product_name or "开发与编程软件", "heuristic")

    if any(h in meta_l for h in _MEDIA_HINTS):
        return ("影音播放", win.file_description or win.product_name or "影音播放软件", "heuristic")

    if any(h in meta_l for h in _OFFICE_HINTS):
        return ("办公学习", win.file_description or win.product_name or "办公或文档软件", "heuristic")

    return None


def resolve_app_info(win: ActiveWindowInfo, memory: MemoryStore) -> ResolvedAppInfo:
    """按优先级解析当前前台软件身份：用户教导/视觉记住 > 内置字典 > 元数据启发 > 标为未知。"""
    proc = (win.process_name or "").strip()
    proc_key = proc.lower()
    default_name = clean_display_name(proc, win.product_name)

    if not proc_key:
        return ResolvedAppInfo(
            process_name="",
            display_name="桌面",
            category="系统桌面",
            description="",
            source="builtin",
            is_unknown=False,
            window_title=win.title,
        )

    # 1. 本地软件认识本（用户亲口纠正优先级最高，其次是视觉学习）
    learned = memory.get_app_profile(proc_key)
    if learned is not None:
        return ResolvedAppInfo(
            process_name=proc,
            display_name=learned.display_name or default_name,
            category=learned.category,
            description=learned.description,
            source=learned.source,
            is_unknown=False,
            window_title=win.title,
        )

    # 2. 内置常见软件字典
    if proc_key in KNOWN_APPS:
        disp, cat, desc = KNOWN_APPS[proc_key]
        return ResolvedAppInfo(
            process_name=proc,
            display_name=disp,
            category=cat,
            description=desc,
            source="builtin",
            is_unknown=False,
            window_title=win.title,
        )

    # 3. 高置信度安装路径 / PE 元数据启发
    inferred = infer_from_metadata(win)
    if inferred is not None:
        cat, desc, src = inferred
        return ResolvedAppInfo(
            process_name=proc,
            display_name=default_name,
            category=cat,
            description=desc,
            source=src,
            is_unknown=False,
            window_title=win.title,
        )

    # 4. 实在不认识 -> 明确标为未知用途软件，严禁模型瞎猜
    raw_meta = win.file_description or win.product_name or ""
    return ResolvedAppInfo(
        process_name=proc,
        display_name=default_name,
        category=UNKNOWN_CATEGORY,
        description=raw_meta,
        source="unknown",
        is_unknown=True,
        window_title=win.title,
    )
