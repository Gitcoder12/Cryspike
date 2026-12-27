from typing import Any
from unittest.mock import patch

import pytest

from cryspike.detector import MiningDetector


def test_normal_usage_does_not_alert() -> None:
    detector = MiningDetector(window_size=3)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=50.0):
        assert detector.analyze_reading(20.0) is False
        assert detector.analyze_reading(25.0) is False
        assert detector.analyze_reading(30.0) is False
        assert detector.suspicious_count == 0


def test_high_gpu_and_busy_cpu_does_not_alert() -> None:
    detector = MiningDetector(window_size=3)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=60.0):
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(90.0) is False
        assert detector.analyze_reading(98.0) is False
        assert detector.suspicious_count == 0


def test_sustained_gpu_high_and_cpu_idle_triggers_when_window_is_full() -> None:
    detector = MiningDetector(window_size=3)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=5.0):
        assert detector.analyze_reading(95.0) is False
        assert detector.suspicious_count == 1
        assert detector.analyze_reading(92.0) is False
        assert detector.suspicious_count == 2
        assert detector.analyze_reading(99.0) is True
        assert detector.suspicious_count == 3
        detector.reset()
        assert detector.suspicious_count == 0
        assert detector.analyze_reading(99.0) is False


def test_normal_sample_breaks_consecutive_window() -> None:
    detector = MiningDetector(window_size=3)
    cpu_samples = [5.0, 80.0, 5.0, 5.0, 5.0]
    with patch("cryspike.detector.psutil.cpu_percent", side_effect=cpu_samples):
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(95.0) is True


def test_missing_gpu_sample_resets_consecutive_window() -> None:
    detector = MiningDetector(window_size=2)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=5.0):
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(None) is False
        assert detector.analyze_reading(95.0) is False
        assert detector.analyze_reading(95.0) is True


def test_excluded_processes_suppress_a_sample_only_when_all_are_excluded() -> None:
    detector = MiningDetector(window_size=2)
    excluded = [{"pid": 10, "name": "blender"}]
    mixed = [{"pid": 10, "name": "blender"}, {"pid": 11, "name": "xmrig"}]
    with patch("cryspike.detector.psutil.cpu_percent", return_value=2.0):
        assert detector.analyze_reading(
            99.0, processes=excluded, excluded_processes=["blend"]
        ) is False
        assert detector.analyze_reading(
            99.0, processes=mixed, excluded_processes=["blend"]
        ) is False
        assert detector.analyze_reading(
            99.0, processes=mixed, excluded_processes=["blend"]
        ) is True


def test_none_process_name_is_never_falsely_excluded() -> None:
    detector = MiningDetector(window_size=1)
    assert detector.analyze_reading(
        99.0,
        processes=[{"pid": 10, "name": None}],
        excluded_processes=["none", "one"],
        cpu_util=2.0,
    ) is True


def test_empty_process_list_does_not_suppress_sample() -> None:
    detector = MiningDetector(window_size=1)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=2.0):
        assert detector.analyze_reading(
            99.0, processes=[], excluded_processes=["blender"]
        ) is True


def test_blank_exclusion_patterns_do_not_suppress() -> None:
    detector = MiningDetector(window_size=1)
    assert detector.analyze_reading(
        99.0,
        processes=[{"pid": 10, "name": "miner"}],
        excluded_processes=["   ", ""],
        cpu_util=2.0,
    ) is True


def test_psutil_unavailable_or_error_resets_window(monkeypatch: pytest.MonkeyPatch) -> None:
    detector = MiningDetector(window_size=2)
    assert detector.analyze_reading(99.0, cpu_util=2.0) is False
    assert detector.suspicious_count == 1

    with patch("cryspike.detector.psutil.cpu_percent", side_effect=OSError("boom")):
        assert detector.analyze_reading(99.0) is False
    assert detector.suspicious_count == 0

    assert detector.analyze_reading(99.0, cpu_util=2.0) is False
    monkeypatch.setattr("cryspike.detector.psutil", None)
    assert detector.analyze_reading(99.0) is False
    assert detector.suspicious_count == 0


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, 101.0])
def test_invalid_gpu_reading_resets_window(value: float) -> None:
    detector = MiningDetector(window_size=2)
    with patch("cryspike.detector.psutil.cpu_percent", return_value=2.0):
        assert detector.analyze_reading(99.0) is False
        assert detector.analyze_reading(value) is False
        assert detector.analyze_reading(99.0) is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"window_size": 0},
        {"window_size": -1},
        {"window_size": True},
        {"gpu_threshold": 101},
        {"cpu_idle_threshold": -1},
    ],
)
def test_invalid_detector_settings_are_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        MiningDetector(**kwargs)


def test_explicit_shared_cpu_sample_does_not_resample_per_detector() -> None:
    first_gpu = MiningDetector(window_size=1)
    second_gpu = MiningDetector(window_size=1)

    with patch(
        "cryspike.detector.psutil.cpu_percent",
        side_effect=AssertionError("shared sample should be reused"),
    ):
        assert first_gpu.analyze_reading(99.0, cpu_util=65.0) is False
        assert second_gpu.analyze_reading(99.0, cpu_util=65.0) is False


def test_invalid_shared_cpu_sample_resets_detector() -> None:
    detector = MiningDetector(window_size=2)
    with patch(
        "cryspike.detector.psutil.cpu_percent",
        side_effect=AssertionError("invalid supplied sample must not resample"),
    ):
        assert detector.analyze_reading(99.0, cpu_util=5.0) is False
        assert detector.analyze_reading(99.0, cpu_util=float("nan")) is False
        assert detector.analyze_reading(99.0, cpu_util=5.0) is False
