"""本地千问视觉桌宠主入口。"""

from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PySide6.QtWidgets import QApplication  # noqa: E402

from config import DB_PATH, PetConfig  # noqa: E402
from memory_store import MemoryStore  # noqa: E402
from ollama_client import OllamaPetClient  # noqa: E402
from pet_ui import DesktopPetWindow  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    config = PetConfig()
    memory = MemoryStore(DB_PATH)
    client = OllamaPetClient(config)

    pet = DesktopPetWindow(config=config, client=client, memory=memory)
    pet.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
