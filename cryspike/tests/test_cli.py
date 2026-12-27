import math
import os
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import Mock

import pytest

from cryspike import cli
from cryspike.config import CryspikeConfig, CryspikeConfigError


class FakeMonitor:
    def __init__(
        self,
        initialized: bool = True,
        gpu_count: int = 1,
        utilization: Optional[float] = 90.0,
    ) -> None:
        self.initialized = initialized
        self.gpu_count = gpu_count
        self.utilization = utilization
        self.shutdown_called = False

    def initialize(self) -> bool:
        return self.initialized

    def get_gpu_count(self) -> int:
        return self.gpu_count

    def get_utilization(self, index: int) -> Optional[float]:
        return self.utilization

    def get_processes(self, index: int) -> list[dict[str, Any]]:
        return [{"pid": 42, "name": "python", "used_memory_mb": 128}]

    def shutdown(self) -> None:
        self.shutdown_called = True


def configure_main(
    monkeypatch: pytest.MonkeyPatch, cfg: CryspikeConfig, monitor: Any
) -> None:
    monkeypatch.setattr(
        cli,
        "CryspikeConfig",
        SimpleNamespace(from_sources=lambda args: cfg),
    )
    monkeypatch.setattr(cli, "NvidiaGPUMonitor", lambda: monitor)
    monkeypatch.setattr(cli, "setup_logging", lambda *args, **kwargs: None)


def test_version_flag_reports_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(["--version"])
    assert exc.value.code == 0
    assert "Cryspike 0.4.0" in capsys.readouterr().out


def test_check_config_prints_redacted_summary_without_gpu(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_file = tmp_path / "custom.toml"
    cfg_file.write_text(
        'interval = 3\nwebhook_url = "https://discord.com/api/webhooks/99/top-secret"\n',
        encoding="utf-8",
    )
    assert cli.main(["--config", str(cfg_file), "--check-config"]) == 0
    output = capsys.readouterr().out
    assert "interval:          3s" in output
    assert "https://discord.com/<redacted>" in output
    assert "top-secret" not in output


def test_invalid_config_returns_exit_code_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "cryspike.cli.CryspikeConfig.from_sources",
        Mock(side_effect=CryspikeConfigError("bad config")),
    )
    assert cli.main([]) == 2
    assert "bad config" in capsys.readouterr().err


def test_unwritable_log_file_returns_exit_code_two(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli,
        "CryspikeConfig",
        SimpleNamespace(from_sources=lambda args: CryspikeConfig(log_file=str(tmp_path))),
    )
    assert cli.main([]) == 2
    assert "Cryspike log file error" in capsys.readouterr().err


def test_setup_logging_creates_log_file(tmp_path: Path) -> None:
    log_path = tmp_path / "nested" / "cryspike.log"
    cli.setup_logging(str(log_path), daemon=True)
    assert log_path.exists()
    cli.setup_logging(None, daemon=True)
    cli.setup_logging(None, daemon=False)


def test_daemon_without_outputs_warns_and_prints_fatal_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monitor = FakeMonitor(initialized=False)
    configure_main(monkeypatch, CryspikeConfig(daemon=True), monitor)
    assert cli.main([]) == 1
    stderr = capsys.readouterr().err
    assert "without --log-file or --webhook" in stderr
    assert "No usable NVIDIA GPU/driver was found" in stderr


def test_missing_nvidia_gpu_returns_exit_code_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = FakeMonitor(initialized=False)
    configure_main(monkeypatch, CryspikeConfig(), monitor)
    assert cli.main([]) == 1


def test_zero_gpus_returns_exit_code_one_and_shuts_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(gpu_count=0)
    configure_main(monkeypatch, CryspikeConfig(), monitor)
    assert cli.main([]) == 1
    assert monitor.shutdown_called is True


def test_out_of_range_gpu_is_rejected_and_monitor_is_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(gpu_count=1)
    configure_main(monkeypatch, CryspikeConfig(gpu=1), monitor)
    assert cli.main([]) == 2
    assert monitor.shutdown_called is True


def test_monitor_stops_cleanly_on_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(utilization=None)
    configure_main(monkeypatch, CryspikeConfig(), monitor)

    class FakeDetector:
        def __init__(self, **kwargs: Any) -> None:
            self.reset_called = False

        def analyze_reading(self, reading: Optional[float], **kwargs: Any) -> bool:
            assert reading is None
            return False

        def reset(self) -> None:
            self.reset_called = True

    monkeypatch.setattr(cli, "MiningDetector", FakeDetector)
    monkeypatch.setattr("cryspike.cli.time.sleep", Mock(side_effect=KeyboardInterrupt))

    assert cli.main([]) == 0
    assert monitor.shutdown_called is True


def test_monitor_stops_cleanly_on_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = FakeMonitor(utilization=10.0)
    configure_main(monkeypatch, CryspikeConfig(), monitor)
    monkeypatch.setattr("psutil.cpu_percent", Mock(side_effect=[0.0, 20.0]))

    def trigger_sigterm(_seconds: int) -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr("cryspike.cli.time.sleep", trigger_sigterm)
    prev_handler = signal.getsignal(signal.SIGTERM)

    assert cli.main([]) == 0
    assert monitor.shutdown_called is True
    assert signal.getsignal(signal.SIGTERM) is prev_handler


def test_alert_path_reports_processes_cpu_and_resets_detector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(utilization=96.0)
    configure_main(monkeypatch, CryspikeConfig(window=1), monitor)
    detector = Mock()
    detector.analyze_reading.return_value = True
    monkeypatch.setattr(cli, "MiningDetector", lambda **kwargs: detector)
    monkeypatch.setattr("psutil.cpu_percent", Mock(side_effect=[0.0, 3.5]))
    alert_mock = Mock()
    monkeypatch.setattr(cli, "alert", alert_mock)
    monkeypatch.setattr("cryspike.cli.time.sleep", Mock(side_effect=KeyboardInterrupt))

    assert cli.main([]) == 0
    alert_mock.assert_called_once_with(
        gpu_idx=0,
        gpu_util=96.0,
        processes=[{"pid": 42, "name": "python", "used_memory_mb": 128}],
        webhook_url=None,
        quiet=False,
        cpu_util=3.5,
    )
    detector.reset.assert_called_once()
    assert monitor.shutdown_called is True


def test_multi_gpu_cycle_uses_one_shared_cpu_measurement_and_first_cycle_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(gpu_count=2, utilization=96.0)
    configure_main(monkeypatch, CryspikeConfig(window=1), monitor)

    detectors: list[Any] = []

    class FakeDetector:
        def __init__(self, **kwargs: Any) -> None:
            self.samples: list[Optional[float]] = []
            detectors.append(self)

        def analyze_reading(self, reading: Optional[float], **kwargs: Any) -> bool:
            self.samples.append(kwargs.get("cpu_util"))
            return False

        def reset(self) -> None:
            pass

    monkeypatch.setattr(cli, "MiningDetector", FakeDetector)
    cpu_samples = Mock(side_effect=[0.0, 55.0, 40.0])
    monkeypatch.setattr("psutil.cpu_percent", cpu_samples)
    monkeypatch.setattr("cryspike.cli.time.sleep", Mock(side_effect=[None, KeyboardInterrupt]))

    assert cli.main([]) == 0
    assert len(detectors) == 2
    assert [detector.samples for detector in detectors] == [[55.0, 40.0], [55.0, 40.0]]
    assert cpu_samples.call_count == 3
    assert cpu_samples.call_args_list[0].kwargs == {"interval": None}
    assert cpu_samples.call_args_list[1].kwargs == {"interval": 0.1}
    assert cpu_samples.call_args_list[2].kwargs == {"interval": None}
    assert monitor.shutdown_called is True


def test_multi_gpu_cpu_sample_failure_is_shared_as_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = FakeMonitor(gpu_count=2, utilization=99.0)
    configure_main(monkeypatch, CryspikeConfig(window=1), monitor)
    samples: list[float] = []

    class FakeDetector:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def analyze_reading(self, reading: Optional[float], **kwargs: Any) -> bool:
            value = kwargs.get("cpu_util")
            assert isinstance(value, float)
            samples.append(value)
            return False

        def reset(self) -> None:
            pass

    monkeypatch.setattr(cli, "MiningDetector", FakeDetector)
    monkeypatch.setattr(
        "psutil.cpu_percent",
        Mock(side_effect=[0.0, RuntimeError("sensor unavailable")]),
    )
    monkeypatch.setattr("cryspike.cli.time.sleep", Mock(side_effect=KeyboardInterrupt))

    assert cli.main([]) == 0
    assert len(samples) == 2
    assert math.isnan(samples[0]) and math.isnan(samples[1])


def test_end_to_end_simulated_multi_gpu_spike_and_exclusion_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate a realistic multi-GPU workload sequence end-to-end through cli.main."""
    # 5 cycles across 2 GPUs:
    # Cycle 0: Gaming (GPU0=95%, GPU1=10%, CPU=65% busy) -> no alert, no process lookup
    # Cycle 1: Excluded Blender render on GPU0 (GPU0=92%, GPU1=91%, CPU=4% idle)
    #          -> GPU0 suppressed (blender), GPU1 streak=1 (xmrig)
    # Cycle 2: Blender + unknown miner on GPU0, xmrig on GPU1 (CPU=3% idle)
    #          -> GPU0 streak=1, GPU1 streak=2 -> ALERT GPU1 + reset GPU1
    # Cycle 3: Unknown miner on GPU0, idle GPU1 (CPU=2% idle)
    #          -> GPU0 streak=2 -> ALERT GPU0 + reset GPU0
    # Cycle 4: Idle -> stop
    gpu_readings: dict[int, list[float]] = {
        0: [95.0, 92.0, 94.0, 96.0, 5.0],
        1: [10.0, 91.0, 93.0, 15.0, 5.0],
    }
    gpu_procs: dict[int, list[list[dict[str, Any]]]] = {
        0: [
            [{"pid": 100, "name": "game", "used_memory_mb": 2048}],
            [{"pid": 101, "name": "blender", "used_memory_mb": 4096}],
            [
                {"pid": 101, "name": "blender", "used_memory_mb": 4096},
                {"pid": 666, "name": "silent-miner", "used_memory_mb": 1024},
            ],
            [{"pid": 666, "name": "silent-miner", "used_memory_mb": 1024}],
            [],
        ],
        1: [
            [],
            [{"pid": 777, "name": "xmrig", "used_memory_mb": 1536}],
            [{"pid": 777, "name": "xmrig", "used_memory_mb": 1536}],
            [],
            [],
        ],
    }

    class ScriptedMonitor:
        def __init__(self) -> None:
            self.cycle = 0
            self.shutdown_called = False
            self.process_queries: list[tuple[int, int]] = []

        def initialize(self) -> bool:
            return True

        def get_gpu_count(self) -> int:
            return 2

        def get_utilization(self, index: int) -> float:
            return gpu_readings[index][self.cycle]

        def get_processes(self, index: int) -> list[dict[str, Any]]:
            self.process_queries.append((self.cycle, index))
            return gpu_procs[index][self.cycle]

        def shutdown(self) -> None:
            self.shutdown_called = True

    monitor = ScriptedMonitor()
    cfg = CryspikeConfig(
        interval=1,
        gpu_threshold=80.0,
        cpu_idle=10.0,
        window=2,
        gpu=-1,
        exclude_processes=["blender"],
    )
    configure_main(monkeypatch, cfg, monitor)

    cpu_sequence = [0.0, 65.0, 4.0, 3.0, 2.0, 1.0]
    monkeypatch.setattr("psutil.cpu_percent", Mock(side_effect=cpu_sequence))

    alerts: list[dict[str, Any]] = []

    def record_alert(**kwargs: Any) -> None:
        alerts.append(kwargs)

    monkeypatch.setattr(cli, "alert", record_alert)

    def advance_cycle(_seconds: int) -> None:
        monitor.cycle += 1
        if monitor.cycle >= 5:
            raise KeyboardInterrupt

    monkeypatch.setattr("cryspike.cli.time.sleep", advance_cycle)

    assert cli.main([]) == 0
    assert monitor.shutdown_called is True

    # Cycle 0 had busy CPU (65%) so get_processes should never be called in cycle 0
    assert all(cycle != 0 for cycle, _ in monitor.process_queries)

    assert len(alerts) == 2
    assert alerts[0]["gpu_idx"] == 1
    assert alerts[0]["gpu_util"] == 93.0
    assert alerts[0]["cpu_util"] == 3.0
    assert alerts[0]["processes"] == [{"pid": 777, "name": "xmrig", "used_memory_mb": 1536}]

    assert alerts[1]["gpu_idx"] == 0
    assert alerts[1]["gpu_util"] == 96.0
    assert alerts[1]["cpu_util"] == 2.0
    assert alerts[1]["processes"] == [
        {"pid": 666, "name": "silent-miner", "used_memory_mb": 1024}
    ]
