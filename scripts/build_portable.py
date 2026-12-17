"""一键构建「Peeko · 藿藿桌宠」Windows 全内置便携绿色包（免 Python / 免 Ollama / 含 AI 与语音模型）。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from PIL import Image


ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
ASSETS_DIR = ROOT_DIR / "assets" / "huohuo"
DEFAULT_OLLAMA_HOME = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama"
DEFAULT_OLLAMA_MODELS = Path(os.environ.get("OLLAMA_MODELS", r"D:\AI\ollama_models"))
DEFAULT_WHISPER_DIR = Path(r"D:\AI\whisper_models\faster-whisper-base")

# 排除桌宠完全用不到的 PySide6 巨型模块，大幅缩减 exe 体积
EXCLUDED_MODULES = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtDesigner",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtHelp",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "matplotlib",
    "scipy",
    "pandas",
]

# 仅保留 CPU 便携运行所需的 Ollama 库（排除数 GB 的 CUDA/ROCm/Vulkan GPU 驱动包）
SKIP_OLLAMA_SUBDIRS = {"cuda_v12", "cuda_v13", "rocm_v7_1", "vulkan"}


USER_GUIDE_TXT = """==========================================================
  Peeko · 藿藿本地千问视觉桌宠（Windows 绿色免安装版）
==========================================================

【开箱即用，无需安装 Python / Ollama，无需联网】
本压缩包已完整内置：
  1. 藿藿桌宠主程序（HuohuoPet.exe）与 1024px 高清多表情立绘
  2. 便携版 Ollama 推理引擎（关闭桌宠后自动退出，不占后台）
  3. 本地视觉大模型 qwen3-vl:2b（全部提示词、人设与原作知识库与作者完全一致）
  4. 本地离线中文语音识别模型 faster-whisper (base/int8)

【怎么启动】
  1. 请先将整个压缩包完整解压到任意文件夹（不要在压缩包预览窗口里直接双击运行！）
  2. 双击文件夹里的 HuohuoPet.exe 即可启动
  3. 首次启动会自动拉起内置本地 AI 引擎（约 2~5 秒），藿藿会出现在屏幕右下角
  4. 任务栏右下角系统托盘也会出现藿藿图标，右键可打开对话/记忆本、控制语音、退出桌宠

【常用操作】
  - 拖拽抛甩：按住藿藿随意拖动，松手自带真实手速惯性与屏幕边缘反弹
  - 摸摸头 / 戳一戳：鼠标在头顶轻抚会开心冒爱心；连续戳身体会委屈/气鼓鼓（摸头哄好）
  - 缩放大小：按住 Ctrl + 鼠标滚轮，在 120px~320px 间自由调节
  - 文字 / 语音对话：右键藿藿 → 打开对话与记忆本；支持单次语音输入与「🎙️ 持续聆听自动回复模式」
  - 休眠唤醒：休眠打盹后，左键单击她即可唤醒
  - 退出桌宠：右键藿藿或托盘图标 → 退出桌宠（内置 AI 进程会自动一并关闭）

【配置建议与注意事项】
  - 系统要求：Windows 10 / 11 64 位，建议内存 >= 16 GB（至少 8 GB 空闲较佳）
  - 所有屏幕识别、对话与语音均 100% 在你的本机离线运行，记忆保存在本目录 data\\pet_memory.db 中，不会上传任何隐私
  - 若 Windows Defender 首次弹出“未知发布者”提示，点击“更多信息”→“仍要运行”即可
"""


def generate_app_icon() -> Path:
    idle_png = ASSETS_DIR / "idle.png"
    ico_path = ASSETS_DIR / "app.ico"
    img = Image.open(idle_png).convert("RGBA")
    bbox = img.getbbox()
    if bbox:
        cropped = img.crop(bbox)
        side = max(cropped.width, cropped.height)
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(cropped, ((side - cropped.width) // 2, (side - cropped.height) // 2), cropped)
        img = canvas
    img.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"[ICON] Generated {ico_path}")
    return ico_path


def run_pyinstaller(work_dir: Path, dist_dir: Path, ico_path: Path) -> Path:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "HuohuoPet",
        "--icon",
        str(ico_path),
        "--paths",
        str(SRC_DIR),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(work_dir),
        "--collect-all",
        "faster_whisper",
        "--collect-all",
        "ctranslate2",
        "--collect-all",
        "onnxruntime",
        "--collect-all",
        "tokenizers",
        "--collect-all",
        "sounddevice",
        "--collect-all",
        "_sounddevice_data",
        "--hidden-import",
        "httpx",
        "--hidden-import",
        "mss",
        "--hidden-import",
        "psutil",
        "--hidden-import",
        "PIL.Image",
        "--hidden-import",
        "PIL.ImageFilter",
    ]
    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(SRC_DIR / "main.py"))

    print("[PYINSTALLER] Running:", " ".join(cmd[:14]), "...")
    subprocess.run(cmd, cwd=str(ROOT_DIR), check=True)
    app_dir = dist_dir / "HuohuoPet"
    if not (app_dir / "HuohuoPet.exe").is_file():
        raise RuntimeError(f"Expected {app_dir / 'HuohuoPet.exe'} not found")

    # 额外清理 _internal/PySide6 里未被使用的大型翻译/qml/qt DLL（若被 hook 带入）
    pyside_dir = app_dir / "_internal" / "PySide6"
    if pyside_dir.is_dir():
        for junk_dir in ("translations", "qml", "plugins/qmltooling", "plugins/multimedia"):
            p = pyside_dir / junk_dir
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
    return app_dir


def copy_assets(bundle_dir: Path) -> None:
    dst = bundle_dir / "assets" / "huohuo"
    dst.mkdir(parents=True, exist_ok=True)
    for f in ASSETS_DIR.iterdir():
        if f.is_file() and f.suffix.lower() in {".png", ".ico"}:
            shutil.copy2(f, dst / f.name)
    print(f"[ASSETS] Copied to {dst}")


def copy_portable_ollama(bundle_dir: Path, ollama_home: Path) -> None:
    src_exe = ollama_home / "ollama.exe"
    src_lib = ollama_home / "lib" / "ollama"
    if not src_exe.is_file() or not src_lib.is_dir():
        raise FileNotFoundError(f"Ollama runtime not found under {ollama_home}")

    dst_root = bundle_dir / "runtime" / "ollama"
    dst_lib = dst_root / "lib" / "ollama"
    dst_lib.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_exe, dst_root / "ollama.exe")

    copied_bytes = src_exe.stat().st_size
    for item in src_lib.iterdir():
        if item.is_dir():
            if item.name in SKIP_OLLAMA_SUBDIRS:
                continue
            shutil.copytree(item, dst_lib / item.name, dirs_exist_ok=True)
            copied_bytes += sum(f.stat().st_size for f in item.rglob("*") if f.is_file())
        else:
            shutil.copy2(item, dst_lib / item.name)
            copied_bytes += item.stat().st_size
    print(f"[OLLAMA] Copied portable CPU runtime ({copied_bytes / 1024 / 1024:.1f} MiB)")


def copy_qwen_model(bundle_dir: Path, ollama_models_root: Path) -> None:
    manifest_rel = Path("manifests") / "registry.ollama.ai" / "library" / "qwen3-vl" / "2b"
    manifest_src = ollama_models_root / manifest_rel
    if not manifest_src.is_file():
        raise FileNotFoundError(f"Model manifest not found: {manifest_src}")

    dst_models = bundle_dir / "models" / "ollama"
    manifest_dst = dst_models / manifest_rel
    manifest_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(manifest_src, manifest_dst)

    manifest = json.loads(manifest_src.read_text(encoding="utf-8"))
    digests: list[str] = []
    if manifest.get("config", {}).get("digest"):
        digests.append(manifest["config"]["digest"])
    for layer in manifest.get("layers", []):
        if layer.get("digest"):
            digests.append(layer["digest"])

    blobs_dst = dst_models / "blobs"
    blobs_dst.mkdir(parents=True, exist_ok=True)
    total_bytes = manifest_src.stat().st_size
    for dg in sorted(set(digests)):
        blob_name = dg.replace(":", "-")
        src_blob = ollama_models_root / "blobs" / blob_name
        if not src_blob.is_file():
            raise FileNotFoundError(f"Missing Ollama blob: {src_blob}")
        shutil.copy2(src_blob, blobs_dst / blob_name)
        total_bytes += src_blob.stat().st_size
    print(f"[QWEN] Copied qwen3-vl:2b ({total_bytes / 1024 / 1024:.1f} MiB)")


def copy_whisper_model(bundle_dir: Path, whisper_src: Path) -> None:
    if not (whisper_src / "model.bin").is_file():
        raise FileNotFoundError(f"Whisper model.bin not found in {whisper_src}")
    dst = bundle_dir / "models" / "whisper" / whisper_src.name
    shutil.copytree(whisper_src, dst, dirs_exist_ok=True)
    total = sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
    print(f"[WHISPER] Copied {whisper_src.name} ({total / 1024 / 1024:.1f} MiB)")


def zip_bundle(bundle_dir: Path, zip_path: Path, compresslevel: int = 6) -> tuple[int, str]:
    if zip_path.exists():
        zip_path.unlink()
    parent = bundle_dir.parent
    files = sorted(p for p in bundle_dir.rglob("*") if p.is_file())
    print(f"[ZIP] Compressing {len(files)} files into {zip_path} (level={compresslevel})...")
    with zipfile.ZipFile(
        zip_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=compresslevel,
        allowZip64=True,
    ) as zf:
        for idx, file_path in enumerate(files, 1):
            arcname = file_path.relative_to(parent).as_posix()
            zf.write(file_path, arcname=arcname)
            if idx % 200 == 0 or file_path.stat().st_size > 100 * 1024 * 1024:
                print(f"  packed {idx}/{len(files)}: {arcname}")

    size = zip_path.stat().st_size
    sha = hashlib.sha256()
    with zip_path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            sha.update(chunk)
    digest = sha.hexdigest()
    print(f"[ZIP] Done: {size / 1024 / 1024:.2f} MiB ({size / 1024 / 1024 / 1024:.3f} GiB) | SHA256={digest}")
    return size, digest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Peeko Huohuo Windows All-in-One Portable Release")
    parser.add_argument("--version", default="v1.0.0", help="Release version tag, e.g. v1.0.0")
    parser.add_argument("--skip-zip", action="store_true", help="Build portable folder only, skip zip")
    parser.add_argument("--zip-only", action="store_true", help="Zip already-built portable folder only")
    parser.add_argument("--compresslevel", type=int, default=6, help="ZIP deflate compression level (1-9)")
    args = parser.parse_args()

    build_work = ROOT_DIR / "build" / "pyinstaller"
    dist_root = ROOT_DIR / "dist"
    bundle_name = f"Peeko-Huohuo-{args.version}-win64-portable"
    bundle_dir = dist_root / bundle_name
    zip_path = dist_root / f"{bundle_name}.zip"

    if not args.zip_only:
        ico_path = generate_app_icon()
        if bundle_dir.exists():
            shutil.rmtree(bundle_dir)
        pyi_dist = build_work / "dist"
        if pyi_dist.exists():
            shutil.rmtree(pyi_dist)

        app_dir = run_pyinstaller(build_work, pyi_dist, ico_path)
        shutil.move(str(app_dir), str(bundle_dir))
        copy_assets(bundle_dir)
        copy_portable_ollama(bundle_dir, DEFAULT_OLLAMA_HOME)
        copy_qwen_model(bundle_dir, DEFAULT_OLLAMA_MODELS)
        copy_whisper_model(bundle_dir, DEFAULT_WHISPER_DIR)
        (bundle_dir / "使用说明.txt").write_text(USER_GUIDE_TXT.strip() + "\n", encoding="utf-8")

        total_unpacked = sum(f.stat().st_size for f in bundle_dir.rglob("*") if f.is_file())
        print(f"[BUNDLE] Ready: {bundle_dir} ({total_unpacked / 1024 / 1024:.1f} MiB unpacked)")

    if not args.skip_zip:
        zip_bundle(bundle_dir, zip_path, compresslevel=args.compresslevel)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
