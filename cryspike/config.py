"""Configuration loading and validation for Cryspike."""

from __future__ import annotations

import importlib
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlsplit

tomllib: Any
if sys.version_info >= (3, 11):
    import tomllib as _tomllib

    tomllib = _tomllib
else:  # pragma: no cover - Python 3.9 and 3.10
    try:
        tomllib = importlib.import_module("tomli")
    except ImportError:
        tomllib = None


class CryspikeConfigError(ValueError):
    """Raised when a configuration source contains invalid values."""


def validate_webhook_url(url: str) -> str:
    """Validate that a webhook URL is a safe HTTPS URL without credentials or control chars."""
    if not isinstance(url, str):
        raise CryspikeConfigError("webhook_url must be a URL string.")
    if not url or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise CryspikeConfigError(
            "webhook_url must be a valid HTTPS URL without whitespace or control characters."
        )
    parsed = urlsplit(url)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise CryspikeConfigError("webhook_url contains an invalid port.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise CryspikeConfigError("webhook_url must be a valid HTTPS URL.")
    return url


def redact_webhook_url(url: Optional[str]) -> str:
    """Return a log-safe representation of a webhook URL with path/token redacted."""
    if not url:
        return "none"
    parsed = urlsplit(url)
    if parsed.scheme and parsed.hostname:
        try:
            port = f":{parsed.port}" if parsed.port is not None else ""
        except ValueError:
            port = ""
        return f"{parsed.scheme}://{parsed.hostname}{port}/<redacted>"
    return "<redacted>"


@dataclass
class CryspikeConfig:
    interval: int = 5
    gpu_threshold: float = 80.0
    cpu_idle: float = 10.0
    window: int = 5
    gpu: int = -1
    exclude_processes: List[str] = field(default_factory=list)
    webhook_url: Optional[str] = None
    log_file: Optional[str] = None
    daemon: bool = False

    _KEYS = frozenset({
        "interval", "gpu_threshold", "cpu_idle", "window", "gpu",
        "exclude_processes", "webhook_url", "log_file", "daemon",
    })

    @classmethod
    def _load_toml_file(cls, path: Path) -> dict[str, Any]:
        if tomllib is None:
            raise CryspikeConfigError(
                "TOML configuration requires tomli on Python 3.9/3.10."
            )
        try:
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except (OSError, ValueError) as exc:
            raise CryspikeConfigError(
                f"Could not read configuration file {path}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise CryspikeConfigError(
                f"Configuration file {path} must contain a TOML table."
            )
        return data

    @classmethod
    def from_sources(cls, cli_args: Any = None) -> "CryspikeConfig":
        """Load defaults, then TOML, environment variables, and CLI overrides."""
        cfg = cls()

        explicit_config: Optional[str] = None
        if cli_args is not None:
            cli_config = getattr(cli_args, "config", None)
            if cli_config is not None:
                if not isinstance(cli_config, str) or not cli_config.strip():
                    raise CryspikeConfigError("config path must be a non-empty file path.")
                explicit_config = cli_config.strip()
        if explicit_config is None:
            env_config = os.getenv("CRYSPIKE_CONFIG")
            if env_config is not None and env_config.strip():
                explicit_config = env_config.strip()

        if explicit_config is not None:
            explicit_path = Path(explicit_config).expanduser()
            if not explicit_path.exists():
                raise CryspikeConfigError(
                    f"Configuration file not found: {explicit_path}"
                )
            data = cls._load_toml_file(explicit_path)
            cls._apply_mapping(cfg, data, str(explicit_path))
        else:
            candidates = (
                Path("cryspike.toml"),
                Path.home() / ".config" / "cryspike" / "config.toml",
                Path.home() / ".cryspike.toml",
            )
            for candidate in candidates:
                if candidate.exists():
                    data = cls._load_toml_file(candidate)
                    cls._apply_mapping(cfg, data, str(candidate))
                    break

        env_values: dict[str, tuple[str, Any]] = {
            "interval": ("CRYSPIKE_INTERVAL", int),
            "gpu_threshold": ("CRYSPIKE_GPU_THRESHOLD", float),
            "cpu_idle": ("CRYSPIKE_CPU_IDLE", float),
            "window": ("CRYSPIKE_WINDOW", int),
            "gpu": ("CRYSPIKE_GPU", int),
        }
        for field_name, (env_name, converter) in env_values.items():
            raw = os.getenv(env_name)
            if raw is not None and raw.strip():
                try:
                    setattr(cfg, field_name, converter(raw))
                except ValueError as exc:
                    raise CryspikeConfigError(
                        f"{env_name} must be a valid {converter.__name__}."
                    ) from exc

        raw_webhook_env = os.getenv("CRYSPIKE_WEBHOOK")
        if raw_webhook_env is not None:
            if not raw_webhook_env.strip():
                cfg.webhook_url = None
            elif any(ch in raw_webhook_env for ch in ("\r", "\n")):
                cfg.webhook_url = raw_webhook_env
            else:
                cfg.webhook_url = raw_webhook_env.strip()
        if os.getenv("CRYSPIKE_LOG_FILE") is not None:
            raw_log = os.environ["CRYSPIKE_LOG_FILE"].strip()
            cfg.log_file = raw_log or None
        if os.getenv("CRYSPIKE_EXCLUDE_PROCESSES") is not None:
            cfg.exclude_processes = [
                item.strip()
                for item in os.environ["CRYSPIKE_EXCLUDE_PROCESSES"].split(",")
                if item.strip()
            ]
        raw_daemon = os.getenv("CRYSPIKE_DAEMON")
        if raw_daemon is not None and raw_daemon.strip():
            cfg.daemon = cls._parse_bool(raw_daemon, "CRYSPIKE_DAEMON")

        if cli_args is not None:
            for field_name in (
                "interval", "gpu_threshold", "cpu_idle", "window", "gpu"
            ):
                value = getattr(cli_args, field_name, None)
                if value is not None:
                    setattr(cfg, field_name, value)
            webhook = getattr(cli_args, "webhook", None)
            if webhook is not None:
                cfg.webhook_url = None if webhook == "" else webhook
            log_file = getattr(cli_args, "log_file", None)
            if log_file is not None:
                cfg.log_file = None if log_file == "" else log_file
            excludes = getattr(cli_args, "exclude_process", None)
            if excludes is not None:
                cfg.exclude_processes = list(excludes)
            daemon = getattr(cli_args, "daemon", None)
            if daemon is not None:
                cfg.daemon = bool(daemon)

        cfg.validate()
        return cfg

    @classmethod
    def _apply_mapping(
        cls, cfg: "CryspikeConfig", values: dict[str, Any], source: str
    ) -> None:
        unknown = sorted(set(values) - cls._KEYS)
        if unknown:
            raise CryspikeConfigError(
                f"Unknown option(s) in {source}: {', '.join(unknown)}"
            )
        for key, value in values.items():
            setattr(cfg, key, value)

    @staticmethod
    def _parse_bool(value: str, source: str) -> bool:
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        raise CryspikeConfigError(
            f"{source} must be one of true/false, yes/no, on/off, or 1/0."
        )

    def validate(self) -> None:
        """Reject values that could cause invalid monitoring or silent misbehavior."""
        if isinstance(self.interval, bool) or not isinstance(self.interval, int):
            raise CryspikeConfigError("interval must be an integer of at least 1 second.")
        if self.interval < 1:
            raise CryspikeConfigError("interval must be at least 1 second.")

        for name, value in (
            ("gpu_threshold", self.gpu_threshold),
            ("cpu_idle", self.cpu_idle),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise CryspikeConfigError(f"{name} must be a number from 0 to 100.")
            if not math.isfinite(float(value)) or not 0 <= value <= 100:
                raise CryspikeConfigError(f"{name} must be a number from 0 to 100.")
        self.gpu_threshold = float(self.gpu_threshold)
        self.cpu_idle = float(self.cpu_idle)

        if isinstance(self.window, bool) or not isinstance(self.window, int):
            raise CryspikeConfigError("window must be a positive integer.")
        if self.window < 1:
            raise CryspikeConfigError("window must be at least 1.")

        if isinstance(self.gpu, bool) or not isinstance(self.gpu, int) or self.gpu < -1:
            raise CryspikeConfigError("gpu must be -1 (all GPUs) or a non-negative index.")

        if not isinstance(self.exclude_processes, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in self.exclude_processes
        ):
            raise CryspikeConfigError("exclude_processes must be a list of non-empty names.")
        self.exclude_processes = [item.strip() for item in self.exclude_processes]

        if self.webhook_url is not None:
            self.webhook_url = validate_webhook_url(self.webhook_url)

        if self.log_file is not None:
            if not isinstance(self.log_file, str) or not self.log_file.strip():
                raise CryspikeConfigError("log_file must be a non-empty path or omitted.")
            self.log_file = self.log_file.strip()

        if not isinstance(self.daemon, bool):
            raise CryspikeConfigError("daemon must be a boolean.")
