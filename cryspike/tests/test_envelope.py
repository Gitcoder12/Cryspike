"""Tests for Cryspike headless telemetry snapshot and defense_envelope/v1 export."""

from __future__ import annotations

import json
from pathlib import Path

from cryspike import cli
from cryspike.envelope import (
    ENVELOPE_SCHEMA,
    compute_envelope_digest,
    evaluate_telemetry_snapshot,
)


def test_evaluate_telemetry_snapshot_flags_sustained_mining_window() -> None:
    samples = [
        {"gpu_index": 0, "gpu_util": 95.0, "cpu_util": 3.0, "processes": [{"name": "xmrig", "pid": 42}]}
        for _ in range(3)
    ]
    envelope = evaluate_telemetry_snapshot(samples, gpu_threshold=80.0, cpu_idle_threshold=10.0, window_size=3)

    assert envelope["schema"] == ENVELOPE_SCHEMA
    assert envelope["source"] == "cryspike"
    assert envelope["status"] == "alert"
    assert envelope["score"] == 65
    assert len(envelope["findings"]) == 1
    assert envelope["findings"][0]["avg_gpu_util"] == 95.0
    assert envelope["sha256"] == compute_envelope_digest(envelope)


def test_evaluate_telemetry_snapshot_respects_excluded_processes() -> None:
    samples = [
        {"gpu_index": 0, "gpu_util": 98.0, "cpu_util": 2.0, "processes": [{"name": "blender", "pid": 99}]}
        for _ in range(4)
    ]
    envelope = evaluate_telemetry_snapshot(
        samples,
        window_size=3,
        excluded_processes=["blender"],
    )
    assert envelope["status"] == "ok"
    assert envelope["score"] == 100
    assert envelope["findings"] == []


def test_cli_snapshot_mode_writes_verified_envelope(tmp_path: Path) -> None:
    snap_path = tmp_path / "gpu_samples.json"
    out_path = tmp_path / "cryspike-envelope.json"
    snap_path.write_text(
        json.dumps(
            {
                "samples": [
                    {"gpu_index": 0, "gpu_util": 22.0, "cpu_util": 35.0, "processes": []},
                    {"gpu_index": 0, "gpu_util": 25.0, "cpu_util": 31.0, "processes": []},
                ]
            }
        ),
        encoding="utf-8",
    )
    exit_code = cli.main(["--snapshot", str(snap_path), "--envelope-out", str(out_path), "--window", "2"])
    assert exit_code == 0
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["schema"] == ENVELOPE_SCHEMA
    assert payload["status"] == "ok"
    assert payload["sha256"] == compute_envelope_digest(payload)
