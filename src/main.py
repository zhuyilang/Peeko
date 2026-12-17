"""本地千问视觉桌宠主入口。"""

from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
SRC_DIR = ROOT_DIR / "src"
if not getattr(sys, "frozen", False) and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PySide6.QtGui import QIcon  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from config import ASSETS_DIR, DB_PATH, PetConfig  # noqa: E402
from memory_store import MemoryStore  # noqa: E402
from ollama_client import OllamaPetClient  # noqa: E402
from ollama_runtime import ManagedOllamaRuntime  # noqa: E402
from pet_ui import DesktopPetWindow  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Peeko · 藿藿桌宠")
    app.setQuitOnLastWindowClosed(False)

    icon_path = ASSETS_DIR / "app.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    config = PetConfig()
    ollama_runtime = ManagedOllamaRuntime(config)
    if ollama_runtime.is_bundled_mode:
        ollama_runtime.start(wait_seconds=15.0)
        app.aboutToQuit.connect(ollama_runtime.stop)

    memory = MemoryStore(DB_PATH)
    client = OllamaPetClient(config)

    pet = DesktopPetWindow(config=config, client=client, memory=memory)
    pet.show()
    try:
        return app.exec()
    finally:
        ollama_runtime.stop()


if __name__ == "__main__":
    raise SystemExit(main())
