"""Headless GPU/CPU telemetry evaluator & `defense_envelope/v1` exporter for Cryspike."""

from __future__ import annotations

import datetime
import hashlib
import json
import math
from collections import deque
from pathlib import Path
from typing import Any, Deque, Optional, Sequence

from cryspike.detector import MiningDetector

ENVELOPE_SCHEMA = "defense_envelope/v1"


def compute_envelope_digest(payload: dict[str, Any]) -> str:
    """Return canonical SHA-256 hex digest of an envelope without its `sha256` field."""
    body = {key: value for key, value in payload.items() if key != "sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _valid_pct(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0.0 <= float(value) <= 100.0
    )


def evaluate_telemetry_snapshot(
    samples: Sequence[dict[str, Any]],
    *,
    gpu_threshold: float = 80.0,
    cpu_idle_threshold: float = 10.0,
    window_size: int = 5,
    excluded_processes: Optional[Sequence[str]] = None,
    generated_at: Optional[str] = None,
) -> dict[str, Any]:
    """Evaluate offline or captured GPU/CPU telemetry windows into a `defense_envelope/v1`."""
    if window_size < 1:
        raise ValueError("window_size must be at least 1.")

    windows: dict[int, Deque[dict[str, Any]]] = {}
    findings: list[dict[str, Any]] = []
    valid_samples = 0

    for idx, sample in enumerate(samples):
        if not isinstance(sample, dict):
            continue
        gpu_idx = int(sample.get("gpu_index", 0))
        gpu_util = sample.get("gpu_util")
        cpu_util = sample.get("cpu_util")
        processes = sample.get("processes")

        if not _valid_pct(gpu_util) or not _valid_pct(cpu_util):
            windows.pop(gpu_idx, None)
            continue

        valid_samples += 1
        if MiningDetector._all_processes_excluded(processes, excluded_processes):
            windows.pop(gpu_idx, None)
            continue

        history = windows.setdefault(gpu_idx, deque(maxlen=window_size))
        if float(gpu_util) >= gpu_threshold and float(cpu_util) <= cpu_idle_threshold:
            history.append(
                {
                    "sample_index": idx,
                    "gpu_util": float(gpu_util),
                    "cpu_util": float(cpu_util),
                    "processes": list(processes) if isinstance(processes, list) else [],
                }
            )
            if len(history) == window_size:
                avg_gpu = round(sum(item["gpu_util"] for item in history) / window_size, 2)
                avg_cpu = round(sum(item["cpu_util"] for item in history) / window_size, 2)
                findings.append(
                    {
                        "severity": "high",
                        "gpu_index": gpu_idx,
                        "sample_index": idx,
                        "avg_gpu_util": avg_gpu,
                        "avg_cpu_util": avg_cpu,
                        "processes": history[-1]["processes"],
                        "message": (
                            f"Sustained high GPU utilization ({avg_gpu:.1f}%) while CPU idle "
                            f"({avg_cpu:.1f}%) over {window_size} consecutive samples."
                        ),
                    }
                )
                history.clear()
        else:
            history.clear()

    score = max(0, 100 - len(findings) * 35)
    timestamp = generated_at or datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    envelope: dict[str, Any] = {
        "schema": ENVELOPE_SCHEMA,
        "source": "cryspike",
        "generated_at": timestamp,
        "status": "alert" if findings else "ok",
        "score": score,
        "findings": findings,
        "metrics": {
            "samples_evaluated": valid_samples,
            "alerts_triggered": len(findings),
            "gpu_threshold": gpu_threshold,
            "cpu_idle_threshold": cpu_idle_threshold,
            "window_size": window_size,
        },
    }
    envelope["sha256"] = compute_envelope_digest(envelope)
    return envelope


def load_snapshot_file(path: Path) -> list[dict[str, Any]]:
    """Load GPU/CPU telemetry samples from JSON array or `{\"samples\": [...]}`."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    records = raw.get("samples", []) if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        raise ValueError("Snapshot JSON must be a list or an object containing a 'samples' list.")
    return [item for item in records if isinstance(item, dict)]
