"""Command-line entry point for Cryspike."""

from __future__ import annotations

import argparse
import logging
import math
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from cryspike import __version__
from cryspike.alerter import alert
from cryspike.config import CryspikeConfig, CryspikeConfigError, redact_webhook_url
from cryspike.detector import MiningDetector
from cryspike.monitor import NvidiaGPUMonitor


class _ShutdownRequested(Exception):
    """Internal exception raised when a graceful termination signal is received."""


def setup_logging(log_file: Optional[str] = None, daemon: bool = False) -> None:
    """Configure console logging, or file-only logging in daemon mode."""
    handlers: list[logging.Handler] = []
    if not daemon:
        handlers.append(logging.StreamHandler(sys.stdout))
    if log_file:
        expanded_log = Path(log_file).expanduser()
        expanded_log.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(expanded_log, encoding="utf-8"))
    if not handlers:
        handlers.append(logging.NullHandler())

    logging.basicConfig(
        level=logging.INFO if not daemon else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


def format_config_summary(cfg: CryspikeConfig) -> str:
    """Render a human-readable summary of effective settings with secrets redacted."""
    gpu_target = "all" if cfg.gpu == -1 else str(cfg.gpu)
    excludes = ", ".join(cfg.exclude_processes) if cfg.exclude_processes else "none"
    return "\n".join(
        [
            f"Cryspike v{__version__} effective configuration:",
            f"  interval:          {cfg.interval}s",
            f"  gpu_threshold:     {cfg.gpu_threshold:.1f}%",
            f"  cpu_idle:          {cfg.cpu_idle:.1f}%",
            f"  window:            {cfg.window} consecutive sample(s)",
            f"  gpu:               {gpu_target}",
            f"  exclude_processes: {excludes}",
            f"  webhook_url:       {redact_webhook_url(cfg.webhook_url)}",
            f"  log_file:          {cfg.log_file or 'none'}",
            f"  daemon:            {cfg.daemon}",
        ]
    )


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cryspike",
        description=(
            "Cryspike: flag sustained high NVIDIA GPU utilization while CPU "
            "utilization remains low."
        ),
        epilog=(
            "Configuration priority: CLI flags > CRYSPIKE_* environment variables > "
            "TOML file (--config, CRYSPIKE_CONFIG, ./cryspike.toml, "
            "~/.config/cryspike/config.toml, or ~/.cryspike.toml)."
        ),
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        metavar="PATH",
        help="Path to a TOML configuration file (overrides default config search)",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate and print effective configuration (with webhook redacted), then exit",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=None,
        help="Seconds between samples (default: 5)",
    )
    parser.add_argument(
        "--gpu-threshold",
        type=float,
        default=None,
        help="High GPU utilization threshold 0-100 (default: 80.0)",
    )
    parser.add_argument(
        "--cpu-idle",
        type=float,
        default=None,
        help="CPU idle threshold 0-100 (default: 10.0)",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=None,
        help="Consecutive suspicious samples required before alerting (default: 5)",
    )
    parser.add_argument(
        "--gpu",
        type=int,
        default=None,
        help="GPU index to monitor; -1 monitors all GPUs (default: -1)",
    )
    parser.add_argument(
        "--exclude-process",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "Ignore samples when every NVML-reported GPU process matches NAME "
            "(repeatable)"
        ),
    )
    parser.add_argument(
        "--webhook",
        type=str,
        default=None,
        help="Discord, Slack, or generic HTTPS webhook URL (pass '' to clear)",
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=None,
        help="Write logs to this file path (pass '' to clear)",
    )
    parser.add_argument(
        "--daemon",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Suppress console output (--no-daemon overrides config/env)",
    )
    parser.add_argument("--version", action="version", version=f"Cryspike {__version__}")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        cfg = CryspikeConfig.from_sources(args)
    except CryspikeConfigError as exc:
        print(f"Cryspike configuration error: {exc}", file=sys.stderr)
        return 2

    if getattr(args, "check_config", False):
        print(format_config_summary(cfg))
        return 0

    try:
        setup_logging(cfg.log_file, daemon=cfg.daemon)
    except OSError as exc:
        print(f"Cryspike log file error: {exc}", file=sys.stderr)
        return 2

    logger = logging.getLogger(__name__)

    def _log_fatal(message: str, *msg_args: object) -> None:
        logger.error(message, *msg_args)
        if cfg.daemon and not cfg.log_file:
            formatted = message % msg_args if msg_args else message
            print(f"Cryspike error: {formatted}", file=sys.stderr)

    if cfg.daemon and not cfg.log_file and not cfg.webhook_url:
        print(
            "Cryspike warning: --daemon mode is enabled without --log-file or "
            "--webhook; alerts will not be logged or delivered anywhere.",
            file=sys.stderr,
        )

    if not cfg.daemon:
        logger.info("Starting Cryspike v%s.", __version__)

    monitor = NvidiaGPUMonitor()
    if not monitor.initialize():
        _log_fatal(
            "No usable NVIDIA GPU/driver was found. Check NVIDIA drivers/nvidia-smi, "
            "or run 'cryspike --check-config' to validate settings without a GPU."
        )
        return 1

    prev_sigterm: Any = None
    installed_sigterm = False
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        def _handle_sigterm(_signum: int, _frame: Any) -> None:
            raise _ShutdownRequested()

        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_sigterm)
        installed_sigterm = True

    try:
        gpu_count = monitor.get_gpu_count()
        if gpu_count < 1:
            _log_fatal("NVML reported no NVIDIA GPUs.")
            return 1

        if cfg.gpu >= gpu_count:
            _log_fatal(
                "GPU index %d is out of range; this system has %d GPU(s).",
                cfg.gpu,
                gpu_count,
            )
            return 2

        targets = [cfg.gpu] if cfg.gpu >= 0 else list(range(gpu_count))
        detectors = {
            index: MiningDetector(
                gpu_threshold=cfg.gpu_threshold,
                cpu_idle_threshold=cfg.cpu_idle,
                window_size=cfg.window,
            )
            for index in targets
        }

        logger.info("Monitoring GPU(s): %s", targets)
        logger.info(
            "Thresholds: GPU >= %.1f%% | CPU <= %.1f%% | window=%d | interval=%ds",
            cfg.gpu_threshold,
            cfg.cpu_idle,
            cfg.window,
            cfg.interval,
        )

        try:
            import psutil
        except ImportError:
            _log_fatal("psutil is unavailable; CPU-idle detection cannot run.")
            return 1

        try:
            psutil.cpu_percent(interval=None)
        except Exception as exc:
            logger.warning(
                "Initial CPU utilization priming failed (%s).",
                type(exc).__name__,
            )

        if not cfg.daemon:
            logger.info("Press Ctrl+C to stop.")

        first_cycle = True
        while True:
            sample_interval = 0.1 if first_cycle else None
            first_cycle = False
            try:
                cycle_cpu_util: float = float(psutil.cpu_percent(interval=sample_interval))
            except Exception as exc:
                logger.warning(
                    "Could not sample CPU utilization for this cycle (%s).",
                    type(exc).__name__,
                )
                cycle_cpu_util = float("nan")

            cpu_looks_idle = (
                math.isfinite(cycle_cpu_util) and cycle_cpu_util <= cfg.cpu_idle
            )

            for index in targets:
                utilization = monitor.get_utilization(index)
                candidate_processes = None
                if (
                    cfg.exclude_processes
                    and cpu_looks_idle
                    and utilization is not None
                    and cfg.gpu_threshold <= utilization <= 100
                ):
                    candidate_processes = monitor.get_processes(index)

                triggered = detectors[index].analyze_reading(
                    utilization,
                    processes=candidate_processes,
                    excluded_processes=cfg.exclude_processes,
                    cpu_util=cycle_cpu_util,
                )
                if triggered and utilization is not None:
                    processes = (
                        candidate_processes
                        if candidate_processes is not None
                        else monitor.get_processes(index)
                    )
                    alert(
                        gpu_idx=index,
                        gpu_util=float(utilization),
                        processes=processes,
                        webhook_url=cfg.webhook_url,
                        quiet=cfg.daemon,
                        cpu_util=cycle_cpu_util if math.isfinite(cycle_cpu_util) else None,
                    )
                    detectors[index].reset()

            time.sleep(cfg.interval)

    except (KeyboardInterrupt, _ShutdownRequested):
        if not cfg.daemon:
            logger.info("Stopped cleanly.")
        return 0
    finally:
        if installed_sigterm:
            signal.signal(signal.SIGTERM, prev_sigterm)
        monitor.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
