from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from app import __version__
from app.config import LOGS_DIR, PROJECT_ROOT, ConfigManager, ensure_writable_temp_env
from app.events import rotate_log_file
from stop_server import stop_local_server


def get_server_health(url: str, timeout: float = 1.0) -> dict | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{url.rstrip('/')}/api/health", timeout=timeout) as resp:
            if resp.status == 200:
                health = json.load(resp)
                if isinstance(health, dict):
                    return health
    except Exception:
        return None
    return None


def is_server_healthy(url: str, timeout: float = 1.0) -> bool:
    return get_server_health(url, timeout) is not None


def should_restart_running_server(
    health: dict, expected_version: str, expected_root: Path
) -> tuple[bool, str]:
    version = health.get("version")
    if version != expected_version:
        if version is None:
            return True, "端口上的服务未报告助手版本"
        return True, f"运行中的后台为 v{version}"

    root = health.get("project_root")
    if root is not None:
        try:
            if isinstance(root, str) and root and Path(root).resolve() == expected_root.resolve():
                return False, ""
        except (OSError, RuntimeError, ValueError):
            pass
        return True, "运行中的后台来自其他目录或报告的目录无效"

    return False, ""


def find_edge_exe() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("msedge")


def main() -> int:
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    cfg = ConfigManager().get()
    server_cfg = cfg.get("server", {})
    host = server_cfg.get("host", "127.0.0.1")
    port = int(server_cfg.get("port", 18765))
    url = f"http://{host}:{port}"

    print(f"[智慧树AI助手] 服务地址：{url}")

    health = get_server_health(url)
    if health is not None:
        restart, reason = should_restart_running_server(health, __version__, PROJECT_ROOT)
        if restart:
            print(f"[切换] {reason}，正在切换到当前目录的 v{__version__}。")
            try:
                stop_local_server(PROJECT_ROOT, port=port)
            except OSError as exc:
                print(f"[错误] 无法调用后台停止脚本：{exc}")
                return 1

            deadline = time.monotonic() + 5.0
            while (remaining := deadline - time.monotonic()) > 0:
                health = get_server_health(url, timeout=min(0.4, remaining))
                if health is None:
                    break
                time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
            else:
                print(f"[错误] 端口 {port} 上的后台仍在运行，无法切换到 v{__version__}。")
                return 1

    if health is None:
        print("[启动] 正在后台启动本地后端服务...")
        env = ensure_writable_temp_env(dict(os.environ))
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        log_dir = LOGS_DIR
        log_dir.mkdir(parents=True, exist_ok=True)
        server_log_path = log_dir / "server.log"
        rotate_log_file(server_log_path)
        creationflags = 0
        if os.name == "nt":
            creationflags = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NO_WINDOW
            )

        try:
            with server_log_path.open("ab") as log_file:
                banner = f"\n==== [{time.strftime('%Y-%m-%d %H:%M:%S')}] 启动智慧树AI助手后端服务 ({url}) ====\n"
                log_file.write(banner.encode("utf-8"))
                log_file.flush()
                proc = subprocess.Popen(
                    [sys.executable, "-s", str(PROJECT_ROOT / "run_server.py")],
                    cwd=str(PROJECT_ROOT),
                    env=env,
                    stdout=log_file,
                    stderr=log_file,
                    creationflags=creationflags,
                )
        except OSError as exc:
            print(f"[错误] 无法启动 v{__version__} 后台：{exc}")
            return 1

        reason = ""
        for _ in range(30):
            health = get_server_health(url, timeout=0.8)
            if health is not None:
                restart, reason = should_restart_running_server(health, __version__, PROJECT_ROOT)
                if not restart:
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.5)

        if health is None or reason:
            detail = reason or "可能被其他程序占用，或后台启动失败"
            print(
                f"[错误] 端口 {port} 未能启动当前目录的 v{__version__} 后台（{detail}），"
                f"请查看日志：{server_log_path}"
            )
            return 1
        print("[启动] 后端服务已就绪。")
    else:
        print("[检测] 后端服务已在运行。")

    edge = find_edge_exe()
    if edge:
        print("[打开] 正在拉起 Edge 极简应用小窗...")
        ui_env = dict(os.environ)
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            ui_env.pop(key, None)
        ui_env["NO_PROXY"] = "127.0.0.1,localhost"
        subprocess.Popen(
            [
                edge,
                f"--app={url}",
                "--window-size=820,760",
                "--no-proxy-server",
            ],
            env=ui_env,
        )
    else:
        print("[提示] 未找到 Edge，使用系统默认浏览器打开...")
        os.startfile(url)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
