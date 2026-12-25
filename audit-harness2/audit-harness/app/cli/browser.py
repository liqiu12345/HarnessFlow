"""Open a short-lived local browser session without exposing the CLI credential."""

import os
import re
import sys
import webbrowser
from urllib.parse import urlencode

from app.cli.client import CliError


def target_path(audit_id=None):
    if audit_id is not None and not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", audit_id):
        raise CliError("任务编号格式不正确")
    return "/ui/audits/" + audit_id if audit_id else "/ui"


def automatic(args):
    desktop = sys.platform in {"darwin", "win32"} or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )
    return (
        desktop
        and sys.stdin.isatty()
        and not any(getattr(args, name, False) for name in ("no_browser", "no_input", "json"))
    )


def open_workbench(client, audit_id=None):
    """Failure to open a viewer must never fail an already submitted audit."""
    path = target_path(audit_id)
    address = client.server + path
    try:
        invitation = client._request("POST", "/api/v1/local/bootstrap")["bootstrap_token"]
        fragment = urlencode({"invite": invitation, "next": path})
        if not webbrowser.open(client.server + "/local/connect#" + fragment, new=2):
            raise RuntimeError("browser unavailable")
        print("已打开工作台：" + address, file=sys.stderr)
        return {"url": address, "opened": True}
    except Exception:
        # Never print exception text: a browser driver might echo its invitation URL.
        print("工作台未能自动打开，审计不受影响。页面：" + address, file=sys.stderr)
        print(
            "请运行 audit-harness ui"
            + (" --audit-id " + audit_id if audit_id else "")
            + " 重新连接。",
            file=sys.stderr,
        )
        return {"url": address, "opened": False}
