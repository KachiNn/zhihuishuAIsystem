import json
import os
from http.client import HTTPConnection
from threading import Thread


MESSAGE = "智慧树助手已暂停刷课，请在电脑的 Edge 课程页手动完成人机验证。"


def _send_qq(bus, recipient, port, token):
    try:
        if not recipient.isascii() or not recipient.isdecimal() or int(recipient) <= 0:
            raise ValueError
        connection = HTTPConnection("127.0.0.1", int(port), timeout=4)
        try:
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            body = json.dumps({"user_id": int(recipient), "message": MESSAGE, "auto_escape": True})
            connection.request("POST", "/send_private_msg", body, headers)
            response = connection.getresponse()
            if response.status != 200 or json.loads(response.read(8192)).get("retcode") != 0:
                raise ValueError
        finally:
            connection.close()
    except Exception:
        bus.log("WARN", "course", "QQ 验证提醒发送失败，请检查本机 OneBot 服务和提醒配置")


def notify_captcha(bus):
    if os.name == "nt":
        try:
            import winsound
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except (ImportError, RuntimeError):
            bus.log("WARN", "course", "无法播放人机验证提示音")
    recipient = os.getenv("ZHS_ALERT_QQ", "").strip()
    if recipient:
        Thread(target=_send_qq, daemon=True, args=(
            bus, recipient, os.getenv("ZHS_ONEBOT_PORT", "3000"), os.getenv("ZHS_ONEBOT_TOKEN", ""),
        )).start()
