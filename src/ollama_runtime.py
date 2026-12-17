"""便携版内置 Ollama 进程托管模块（零外部安装、独立端口防冲突、退出自动回收）。"""

from __future__ import annotations

import atexit
import os
from pathlib import Path
import socket
import subprocess
import time
from typing import Optional

import httpx
import psutil

from config import BUNDLED_OLLAMA_EXE, BUNDLED_OLLAMA_MODELS, DATA_DIR, PetConfig


def _pick_free_port(preferred: int = 11439) -> int:
    for port in (preferred, 11440, 11441, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred


class ManagedOllamaRuntime:
    """在便携包模式下自动拉起内置 runtime/ollama/ollama.exe，退出时自动清理子进程树。"""

    def __init__(
        self,
        config: PetConfig,
        ollama_exe: Path = BUNDLED_OLLAMA_EXE,
        models_dir: Path = BUNDLED_OLLAMA_MODELS,
    ) -> None:
        self.config = config
        self.ollama_exe = ollama_exe
        self.models_dir = models_dir
        self._proc: Optional[subprocess.Popen] = None
        self._log_fh = None
        self._started_here: bool = False

    @property
    def is_bundled_mode(self) -> bool:
        return self.ollama_exe.is_file() and self.models_dir.is_dir()

    def start(self, wait_seconds: float = 15.0) -> bool:
        """若存在便携内置 Ollama，则以独立端口静默启动并更新 config.ollama_base_url。"""
        if not self.is_bundled_mode:
            return False

        port = _pick_free_port(11439)
        host_addr = f"127.0.0.1:{port}"
        base_url = f"http://{host_addr}"

        env = os.environ.copy()
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(k, None)
        env["OLLAMA_HOST"] = host_addr
        env["OLLAMA_MODELS"] = str(self.models_dir)
        env["OLLAMA_KEEP_ALIVE"] = "10m"
        env["OLLAMA_NOPRUNE"] = "1"
        env.setdefault("OLLAMA_NUM_PARALLEL", "1")

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_path = DATA_DIR / "ollama_runtime.log"
        self._log_fh = log_path.open("wb")

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        self._proc = subprocess.Popen(
            [str(self.ollama_exe), "serve"],
            cwd=str(self.ollama_exe.parent),
            env=env,
            stdout=self._log_fh,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        self._started_here = True
        self.config.ollama_base_url = base_url
        atexit.register(self.stop)

        deadline = time.monotonic() + wait_seconds
        with httpx.Client(base_url=base_url, timeout=2.0, trust_env=False) as probe:
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    return False
                try:
                    resp = probe.get("/api/tags")
                    if resp.status_code == 200:
                        return True
                except Exception:
                    pass
                time.sleep(0.25)
        return False

    def stop(self) -> None:
        """干净终止本进程启动的便携 Ollama 及其模型 runner 子进程。"""
        proc = self._proc
        self._proc = None
        if proc is not None and self._started_here:
            try:
                parent = psutil.Process(proc.pid)
                children = parent.children(recursive=True)
                for child in children:
                    try:
                        child.terminate()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                parent.terminate()
                _, alive = psutil.wait_procs([parent, *children], timeout=3.0)
                for p in alive:
                    try:
                        p.kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                try:
                    proc.terminate()
                except Exception:
                    pass
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None
