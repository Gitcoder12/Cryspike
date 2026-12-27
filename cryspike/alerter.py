"""Console and HTTPS webhook alert delivery for Cryspike."""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from cryspike import __version__
from cryspike.config import CryspikeConfigError, validate_webhook_url

logger = logging.getLogger(__name__)


def _sanitize_name(raw_name: Any) -> str:
    text = str(raw_name) if raw_name is not None else ""
    cleaned = "".join(
        " " if (ch in "\r\n\t" or ord(ch) < 32 or ord(ch) == 127) else ch
        for ch in text
    )
    cleaned = " ".join(cleaned.replace("`", "'").split())
    return cleaned or "unknown"


def _safe_process_text(processes: List[Dict[str, Any]]) -> str:
    if not processes:
        return (
            "No GPU processes were reported by NVML "
            "(visibility may be limited by driver or permissions; "
            "inspect active processes independently)."
        )
    lines = []
    for process in processes:
        name = _sanitize_name(process.get("name", "unknown"))
        lines.append(
            f"PID {process.get('pid', '?')} | {name} | "
            f"{process.get('used_memory_mb', 0)} MB"
        )
    return "\n".join(lines)


def _valid_cpu(cpu_util: Optional[float]) -> bool:
    return (
        cpu_util is not None
        and isinstance(cpu_util, (int, float))
        and not isinstance(cpu_util, bool)
        and math.isfinite(float(cpu_util))
    )


def _is_discord_host(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    return (
        host in {"discord.com", "discordapp.com"}
        or host.endswith(".discord.com")
        or host.endswith(".discordapp.com")
    )


def format_discord_embed(
    gpu_idx: int,
    gpu_util: float,
    processes: List[Dict[str, Any]],
    cpu_util: Optional[float] = None,
) -> Dict[str, Any]:
    """Build a Discord webhook payload within Discord's field-size limit."""
    process_text = _safe_process_text(processes)
    if len(process_text) > 1000:
        process_text = process_text[:997] + "..."

    fields: List[Dict[str, Any]] = [
        {"name": "GPU", "value": str(gpu_idx), "inline": True},
        {"name": "GPU Utilization", "value": f"{gpu_util:.1f}%", "inline": True},
    ]
    if _valid_cpu(cpu_util):
        assert cpu_util is not None
        fields.append(
            {"name": "CPU Utilization", "value": f"{float(cpu_util):.1f}%", "inline": True}
        )
    fields.append({"name": "Processes", "value": process_text, "inline": False})

    return {
        "allowed_mentions": {"parse": []},
        "embeds": [{
            "title": "Cryspike: suspicious GPU activity",
            "color": 16733525,
            "fields": fields,
            "footer": {
                "text": "Cryspike heuristic alert — verify active processes before taking action"
            },
        }],
    }


def format_text_message(
    gpu_idx: int,
    gpu_util: float,
    processes: List[Dict[str, Any]],
    cpu_util: Optional[float] = None,
) -> Dict[str, str]:
    """Build a Slack-compatible and generic incoming-webhook payload."""
    cpu_suffix = ""
    if _valid_cpu(cpu_util):
        assert cpu_util is not None
        cpu_suffix = f" | CPU: {float(cpu_util):.1f}%"
    message = (
        f"Cryspike alert: suspicious GPU activity\n"
        f"GPU: {gpu_idx} | Utilization: {gpu_util:.1f}%{cpu_suffix}\n"
        f"{_safe_process_text(processes)}\n"
        f"Note: heuristic signal only; verify active processes before taking action."
    )
    return {"text": message[:3500]}


def _payload_for_url(
    url: str,
    gpu_idx: int,
    gpu_util: float,
    processes: List[Dict[str, Any]],
    cpu_util: Optional[float] = None,
) -> Dict[str, Any]:
    hostname = (urlsplit(url).hostname or "").lower()
    if _is_discord_host(hostname):
        return format_discord_embed(gpu_idx, gpu_util, processes, cpu_util=cpu_util)
    return format_text_message(gpu_idx, gpu_util, processes, cpu_util=cpu_util)


def send_webhook(url: str, payload: Dict[str, Any]) -> bool:
    """Send JSON to an HTTPS webhook; never log the URL because it may contain a token."""
    try:
        validated_url = validate_webhook_url(url)
    except CryspikeConfigError as exc:
        logger.error("Rejected webhook URL: %s", exc)
        return False

    try:
        data = json.dumps(payload).encode("utf-8")
        request = Request(
            validated_url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "User-Agent": f"Cryspike/{__version__}",
            },
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            status = int(response.status)
            return 200 <= status < 300
    except Exception as exc:  # network errors and serialization errors are non-fatal
        logger.error("Webhook delivery failed (%s).", type(exc).__name__)
        return False


def alert(
    gpu_idx: int,
    gpu_util: float,
    processes: List[Dict[str, Any]],
    webhook_url: Optional[str] = None,
    quiet: bool = False,
    cpu_util: Optional[float] = None,
) -> None:
    """Emit an alert locally and optionally send it to a webhook."""
    heading = "CRYSPIKE ALERT: SUSPICIOUS GPU ACTIVITY"
    cpu_suffix = ""
    if _valid_cpu(cpu_util):
        assert cpu_util is not None
        cpu_suffix = f" | CPU {float(cpu_util):.1f}%"
    details = (
        f"GPU {gpu_idx} | Utilization {gpu_util:.1f}%{cpu_suffix}\n"
        f"{_safe_process_text(processes)}\n"
        f"Note: heuristic signal only; verify active processes before taking action."
    )

    if quiet:
        logger.warning("%s | %s", heading, details.replace("\n", " | "))
    else:
        print("\n" + "=" * 64)
        print(heading)
        print(details)
        print("=" * 64 + "\n")

    if webhook_url:
        payload = _payload_for_url(
            webhook_url, gpu_idx, gpu_util, processes, cpu_util=cpu_util
        )
        if send_webhook(webhook_url, payload):
            logger.info("Webhook notification sent.")
        else:
            logger.warning("Webhook notification was not delivered.")
