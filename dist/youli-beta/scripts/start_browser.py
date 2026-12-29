"""启动独立的本机 CDP 浏览器，不修改系统执行策略。"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def find_browser():
    cached_root = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    # Prefer the Chromium bundled with Playwright. On Windows a system Chrome
    # installation can exist but fail to start with a side-by-side error.
    candidates = sorted(cached_root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
    candidates.extend(
        [
            Path(os.environ.get("ProgramFiles", "C:/Program Files"))
            / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
            / "Microsoft/Edge/Application/msedge.exe",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    for name in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"):
        executable = shutil.which(name)
        if executable:
            return executable
    raise RuntimeError("No Chromium/Chrome/Edge found. Pass --executable with its full path.")


def launch_browser(port=9222, visible=False, executable=None, profile=None):
    if not 1024 <= port <= 65535:
        raise ValueError("Port must be between 1024 and 65535")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
    profile_path = Path(profile or ROOT / "data" / "browser-profile").resolve()
    profile_path.mkdir(parents=True, exist_ok=True)
    args = [
        executable or find_browser(),
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=" + str(port),
        "--user-data-dir=" + str(profile_path),
        "--window-size=1600,1000",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if not visible:
        args.append("--headless=new")
    args.append("about:blank")
    process = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    endpoint = f"http://127.0.0.1:{port}"
    local_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(40):
        try:
            with local_http.open(endpoint + "/json/version", timeout=1) as response:
                if json.load(response).get("webSocketDebuggerUrl"):
                    return process, endpoint, profile_path
        except Exception:
            if process.poll() is not None:
                break
            time.sleep(0.2)
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    raise RuntimeError("CDP did not start. Check whether this dedicated profile is already open.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9222)
    display = parser.add_mutually_exclusive_group()
    display.add_argument("--visible", dest="visible", action="store_true", default=True)
    display.add_argument("--headless", dest="visible", action="store_false")
    parser.add_argument("--executable")
    parser.add_argument("--profile")
    args = parser.parse_args()
    try:
        process, endpoint, profile = launch_browser(
            args.port, args.visible, args.executable, args.profile
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, str(error) + "\n")
    print(json.dumps({"cdp_url": endpoint, "pid": process.pid, "profile": str(profile)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
