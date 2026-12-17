"""直接通过标准 HTTP 断点/流式下载 faster-whisper-base 模型到 D 盘（彻底避开 hf_xet 卡死）。"""

from __future__ import annotations

from pathlib import Path
import sys
import httpx

MODEL_DIR = Path(r"D:\AI\whisper_models\faster-whisper-base")
FILES = ("config.json", "vocabulary.txt", "tokenizer.json", "model.bin")
MIRRORS = (
    ("hf-mirror(直连)", "https://hf-mirror.com/Systran/faster-whisper-base/resolve/main/", False),
    ("hf-mirror(代理)", "https://hf-mirror.com/Systran/faster-whisper-base/resolve/main/", True),
    ("huggingface(代理)", "https://huggingface.co/Systran/faster-whisper-base/resolve/main/", True),
)


def download_file(filename: str) -> None:
    dst = MODEL_DIR / filename
    if dst.exists() and dst.stat().st_size > 100:
        if filename != "model.bin" or dst.stat().st_size > 100_000_000:
            print(f"[SKIP] {filename} 已存在 ({dst.stat().st_size / 1048576:.1f} MB)")
            return

    last_err = None
    for label, base_url, trust_env in MIRRORS:
        url = base_url + filename
        try:
            with httpx.Client(
                timeout=httpx.Timeout(20.0, read=60.0),
                follow_redirects=True,
                trust_env=trust_env,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        last_err = f"{label}: HTTP {resp.status_code}"
                        continue
                    total = int(resp.headers.get("content-length") or 0)
                    tmp = dst.with_suffix(dst.suffix + ".part")
                    written = 0
                    next_log = 20 * 1024 * 1024
                    with open(tmp, "wb") as fh:
                        for chunk in resp.iter_bytes(262144):
                            fh.write(chunk)
                            written += len(chunk)
                            if total > 10_000_000 and written >= next_log:
                                print(
                                    f"  [{label}] {filename}: {written / 1048576:.1f} / {total / 1048576:.1f} MB",
                                    flush=True,
                                )
                                next_log += 25 * 1024 * 1024
                    if total and written < total:
                        last_err = f"{label}: incomplete {written}/{total}"
                        continue
                    tmp.replace(dst)
                    print(f"[OK] {filename} ({written / 1048576:.2f} MB) via {label}", flush=True)
                    return
        except Exception as exc:
            last_err = f"{label}: {exc}"
    raise RuntimeError(f"下载 {filename} 失败: {last_err}")


def main() -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        download_file(f)
    print(f"ALL WHISPER FILES READY AT: {MODEL_DIR}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
