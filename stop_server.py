from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

from app.config import PROJECT_ROOT, ConfigManager


def _graceful_shutdown(port: int, timeout: float = 20.0) -> bool:
    """先请后台优雅退出（关浏览器把登录 cookie 写盘），失败再回退到强杀。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/shutdown", data=b"{}", method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=6) as resp:
            if resp.status >= 400:
                return False
    except Exception:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1.0) as resp:
                if resp.status >= 400:
                    return True
        except Exception:
            return True
        time.sleep(0.4)
    return False


_STOP_SCRIPT = r"""
$root = $env:ZHS_STOP_ROOT
$port = [int]$env:ZHS_STOP_PORT
try {
    $listenerIds = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop |
        Select-Object -ExpandProperty OwningProcess)
} catch {
    # A missing cmdlet or inaccessible TCP table can be handled by netstat.
    $listenerIds = @()
}
if (-not $listenerIds) {
    # A listener's remote endpoint is unspecified and has port zero.
    $listenerPattern = '^\s*TCP\s+\S+:' + $port + '\s+(?:0\.0\.0\.0|\[::\]):0\s+\S+\s+(\d+)\s*$'
    $listenerIds = @(netstat.exe -ano | ForEach-Object {
        if ($_ -match $listenerPattern) { [int]$Matches[1] }
    })
}

$localRunner = Join-Path $root 'run_server.py'
$runnerArgument = '^(?:"[^"]+"|\S+)\s+(?:-[sSEIBuOqv]+\s+)*(?:"(?<script>(?:[^"]*[\\/])?run_server\.py)"|(?<script>(?:[^\s"]*[\\/])?run_server\.py))(?=\s|$)'
$uvicornCommand = '\s(?:-m\s+uvicorn|"[^"]*[\\/]uvicorn\.exe"|[^\s"]*[\\/]uvicorn\.exe)(?=\s|$)'
$uvicornApp = '\s"?app\.main(?::[A-Za-z_]\w*)?"?(?=\s|$)'
$procs = Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
    $command = $_.CommandLine
    if (-not $command) { return $false }

    if ($_.Name -eq 'python.exe' -and $command -match $runnerArgument) {
        $runner = $Matches['script'].Replace('/', '\')
        return ($runner -eq $localRunner -or $_.ProcessId -in $listenerIds)
    }

    $runsUvicorn = $_.Name -eq 'uvicorn.exe' -or
        ($_.Name -eq 'python.exe' -and $command -match $uvicornCommand)
    return ($_.ProcessId -in $listenerIds -and $runsUvicorn -and $command -match $uvicornApp)
}

if (-not $procs) {
    Write-Host '[提示] 未发现正在运行的智慧树助手后台服务。'
    exit 0
}

$failed = $false
foreach ($p in $procs) {
    Write-Host ('[停止] 正在结束后台服务 PID=' + $p.ProcessId)
    try {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
    } catch {
        Write-Warning ('无法结束后台服务 PID=' + $p.ProcessId + '：' + $_.Exception.Message)
        $failed = $true
    }
}
if ($failed) { exit 1 }
Write-Host '[完成] 后台服务已停止。'
"""


def stop_local_server(project_root: Path | None = None, port: int | None = None) -> int:
    root = (project_root or PROJECT_ROOT).resolve()
    if port is None:
        try:
            port = int(ConfigManager().get()["server"]["port"])
        except Exception:
            port = 18765

    if _graceful_shutdown(port):
        print("[完成] 后台服务已保存登录状态并正常退出。")
        return 0

    env = dict(os.environ)
    env["ZHS_STOP_ROOT"] = str(root)
    env["ZHS_STOP_PORT"] = str(port)
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", _STOP_SCRIPT], env=env, check=False
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(stop_local_server())
