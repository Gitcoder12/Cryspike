import logging
from types import SimpleNamespace
from typing import Any

import pytest

from cryspike.monitor import NvidiaGPUMonitor


def test_monitor_reports_unavailable_when_nvml_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cryspike.monitor.pynvml", None)
    monitor = NvidiaGPUMonitor()
    assert monitor.initialize() is False
    assert monitor.get_gpu_count() == 0
    assert monitor.get_utilization(0) is None
    assert monitor.get_processes(0) == []
    monitor.shutdown()


def test_monitor_reads_and_deduplicates_processes_including_mps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeNVMLError(Exception):
        pass

    compute_proc = SimpleNamespace(pid=123, usedGpuMemory=2 * 1024 * 1024)
    graphics_proc = SimpleNamespace(pid=123, usedGpuMemory=5 * 1024 * 1024)
    mps_proc = SimpleNamespace(pid=456, usedGpuMemory=2**64 - 1)
    bad_pid_proc = SimpleNamespace(pid=None, usedGpuMemory=1024 * 1024)
    bool_mem_proc = SimpleNamespace(pid=789, usedGpuMemory=True)

    def fake_name(pid: int) -> Any:
        if pid == 123:
            return b"python\x00\x00"
        if pid == 456:
            return "mps-worker"
        raise FakeNVMLError("no permission")

    fake = SimpleNamespace(
        NVMLError=FakeNVMLError,
        NVML_VALUE_NOT_AVAILABLE=2**64 - 1,
        nvmlInit=lambda: None,
        nvmlShutdown=lambda: None,
        nvmlDeviceGetCount=lambda: 1,
        nvmlDeviceGetHandleByIndex=lambda index: index,
        nvmlDeviceGetUtilizationRates=lambda handle: SimpleNamespace(gpu=88),
        nvmlDeviceGetComputeRunningProcesses=lambda handle: [compute_proc, bad_pid_proc],
        nvmlDeviceGetGraphicsRunningProcesses=lambda handle: [graphics_proc, bool_mem_proc],
        nvmlDeviceGetMPSComputeRunningProcesses=lambda handle: [mps_proc],
        nvmlSystemGetProcessName=fake_name,
    )
    monkeypatch.setattr("cryspike.monitor.pynvml", fake)

    with NvidiaGPUMonitor() as monitor:
        assert monitor.initialize() is True
        assert monitor.initialize() is True  # idempotent
        assert monitor.get_gpu_count() == 1
        assert monitor.get_utilization(0) == 88.0
        assert monitor.get_processes(0) == [
            {"pid": 123, "name": "python", "used_memory_mb": 5},
            {"pid": 456, "name": "mps-worker", "used_memory_mb": 0},
            {"pid": 789, "name": "unknown", "used_memory_mb": 0},
        ]
    assert monitor.get_gpu_count() == 0


def test_monitor_handles_nvml_errors_and_warns_on_permission_denied(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class FakeNVMLError(Exception):
        pass

    def fail(*args: Any) -> Any:
        raise FakeNVMLError("denied")

    fake = SimpleNamespace(
        NVMLError=FakeNVMLError,
        nvmlInit=lambda: None,
        nvmlShutdown=fail,
        nvmlDeviceGetCount=fail,
        nvmlDeviceGetHandleByIndex=lambda index: index,
        nvmlDeviceGetUtilizationRates=fail,
        nvmlDeviceGetComputeRunningProcesses=fail,
        nvmlDeviceGetGraphicsRunningProcesses=fail,
    )
    monkeypatch.setattr("cryspike.monitor.pynvml", fake)

    monitor = NvidiaGPUMonitor()
    assert monitor.initialize() is True
    assert monitor.get_gpu_count() == 0
    assert monitor.get_utilization(0) is None

    with caplog.at_level(logging.WARNING):
        assert monitor.get_processes(0) == []
    assert "process enumeration failed for GPU 0" in caplog.text

    monitor.shutdown()
    assert monitor.get_gpu_count() == 0


def test_monitor_handles_init_and_handle_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeNVMLError(Exception):
        pass

    def fail(*args: Any) -> Any:
        raise FakeNVMLError("driver unavailable")

    fake_fail_init = SimpleNamespace(NVMLError=FakeNVMLError, nvmlInit=fail)
    monkeypatch.setattr("cryspike.monitor.pynvml", fake_fail_init)
    monitor = NvidiaGPUMonitor()
    assert monitor.initialize() is False

    fake_fail_handle = SimpleNamespace(
        NVMLError=FakeNVMLError,
        nvmlInit=lambda: None,
        nvmlShutdown=lambda: None,
        nvmlDeviceGetHandleByIndex=fail,
    )
    monkeypatch.setattr("cryspike.monitor.pynvml", fake_fail_handle)
    assert monitor.initialize() is True
    assert monitor.get_processes(0) == []
    monitor.shutdown()
