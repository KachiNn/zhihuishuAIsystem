from __future__ import annotations

import os
import sys
import uvicorn

from app.config import ConfigManager


def main() -> int:
    # Ensure local loopback never goes through system VPN proxy
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    cfg = ConfigManager().get()
    server_cfg = cfg.get("server", {})
    host = server_cfg.get("host", "127.0.0.1")
    port = int(server_cfg.get("port", 18765))

    uvicorn.run("app.main:app", host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
