"""Push notifications to the seller's phone through ntfy (https://ntfy.sh or a self-hosted server)."""

from __future__ import annotations

import logging
import urllib.request

from .config import NtfyCfg

log = logging.getLogger("notify")


def ntfy(cfg: NtfyCfg, message: str, *, title: str = "", tags: str = "", priority: int = 3, click: str = "",
         opener=urllib.request.urlopen) -> bool:
    """Send one notification. Never raises: a notification that fails must not stop the worker."""
    if not cfg.topic:
        return False
    headers = {"Priority": str(priority)}
    if title:
        headers["Title"] = title.encode("utf-8").decode("latin-1")  # HTTP headers are latin-1
    if tags:
        headers["Tags"] = tags
    if click:
        headers["Click"] = click
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"
    req = urllib.request.Request(f"{cfg.server.rstrip('/')}/{cfg.topic}", data=message.encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with opener(req, timeout=10) as r:
            return 200 <= r.status < 300
    except Exception as exc:  # noqa: BLE001
        log.warning("ntfy: %s", exc)
        return False
