# -*- coding: utf-8 -*-
"""
vteq_sender.py - إرسال القياسات مباشرة في الذاكرة إلى VTEQ_Client عبر HTTP + UDP Auto-Discovery.
"""
from __future__ import annotations

import configparser
import json
import socket
import urllib.error
import urllib.request
from typing import Callable, Dict, Optional, Tuple

Log = Callable[[str], None]


def _load_sender_cfg() -> Tuple[str, int, str]:
    cfg = configparser.ConfigParser()
    cfg.read("vteq_config.ini", encoding="utf-8")
    host = cfg.get("VTEQ", "host", fallback="auto").strip()
    port = cfg.getint("VTEQ", "port", fallback=8765)
    token = cfg.get("VTEQ", "token", fallback="VTEQ_SYNC_2026").strip()
    return host, port, token


def discover_vteq_client(
    line_id: str = "ANY",
    base_port: int = 8765,
    timeout: float = 1.0,
) -> Optional[Tuple[str, int]]:
    """يبحث تلقائياً في الشبكة المحلية عن حاسوب الخط المطلوب عبر UDP Broadcast."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        query = f"DISCOVER_VTEQ:{line_id}".encode("utf-8")
        sock.sendto(query, ("255.255.255.255", base_port + 1))
        data, addr = sock.recvfrom(1024)
        info = json.loads(data.decode("utf-8"))
        return addr[0], int(info.get("port", base_port))
    except Exception:  # noqa: BLE001
        return None
    finally:
        sock.close()


def push_to_vteq_client(
    plate: str,
    files_data: Dict[str, Dict[str, str]],
    log: Log,
    line_id: Optional[str] = None,
) -> bool:
    plate_clean = plate.replace(" ", "").strip()
    if not plate_clean:
        return False

    host, port, token = _load_sender_cfg()
    target_line = (line_id or "ANY").strip()

    if host.lower() in ("", "auto"):
        found = discover_vteq_client(line_id=target_line, base_port=port)
        if not found and target_line != "ANY":
            found = discover_vteq_client(line_id="ANY", base_port=port)
        if not found:
            log(f"VTEQ Client WARN : تعذر اكتشاف حاسوب الخط ({target_line}) في الشبكة.")
            return False
        host, port = found

    url = f"http://{host}:{port}/sync"
    body = json.dumps({"plate": plate_clean, "files": files_data}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Token": token,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            if res.get("ok"):
                log(f"VTEQ Client OK ({host}:{port}) : INDEXCODE={res.get('indexcode')}")
                return True
            log(f"VTEQ Client ERREUR : {res.get('error')}")
            return False
    except urllib.error.URLError as exc:
        log(f"VTEQ Client WARN ({host}:{port}) : {exc.reason}")
        return False
    except Exception as exc:  # noqa: BLE001
        log(f"VTEQ Client ERREUR ({host}:{port}) : {exc}")
        return False