from argparse import Namespace
from pathlib import Path

import pytest

from cryspike.config import (
    CryspikeConfig,
    CryspikeConfigError,
    redact_webhook_url,
    validate_webhook_url,
)

ENV_NAMES = [
    "CRYSPIKE_CONFIG",
    "CRYSPIKE_INTERVAL",
    "CRYSPIKE_GPU_THRESHOLD",
    "CRYSPIKE_CPU_IDLE",
    "CRYSPIKE_WINDOW",
    "CRYSPIKE_GPU",
    "CRYSPIKE_WEBHOOK",
    "CRYSPIKE_LOG_FILE",
    "CRYSPIKE_EXCLUDE_PROCESSES",
    "CRYSPIKE_DAEMON",
]


def sandbox_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def test_defaults_are_valid(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sandbox_config(monkeypatch, tmp_path)
    cfg = CryspikeConfig.from_sources()
    assert cfg.interval == 5
    assert cfg.gpu_threshold == 80.0
    assert cfg.cpu_idle == 10.0
    assert cfg.window == 5
    assert cfg.gpu == -1
    assert cfg.exclude_processes == []
    assert cfg.daemon is False


def test_cli_overrides_environment_and_toml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    (tmp_path / "cryspike.toml").write_text(
        "interval = 7\ngpu_threshold = 75.0\ndaemon = true\n", encoding="utf-8"
    )
    monkeypatch.setenv("CRYSPIKE_INTERVAL", "8")
    args = Namespace(
        config=None,
        interval=9,
        gpu_threshold=None,
        cpu_idle=None,
        window=None,
        gpu=None,
        webhook=None,
        log_file=None,
        exclude_process=None,
        daemon=False,
    )
    cfg = CryspikeConfig.from_sources(args)
    assert cfg.interval == 9
    assert cfg.gpu_threshold == 75.0
    assert cfg.daemon is False


def test_environment_overrides_toml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sandbox_config(monkeypatch, tmp_path)
    (tmp_path / "cryspike.toml").write_text(
        "interval = 7\nwebhook_url = 'https://example.com/hook'\n", encoding="utf-8"
    )
    monkeypatch.setenv("CRYSPIKE_INTERVAL", "8")
    monkeypatch.setenv("CRYSPIKE_WEBHOOK", "")
    monkeypatch.setenv("CRYSPIKE_LOG_FILE", " /tmp/cryspike.log ")
    monkeypatch.setenv("CRYSPIKE_DAEMON", "yes")
    cfg = CryspikeConfig.from_sources()
    assert cfg.interval == 8
    assert cfg.webhook_url is None
    assert cfg.log_file == "/tmp/cryspike.log"
    assert cfg.daemon is True


def test_explicit_config_flag_and_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sandbox_config(monkeypatch, tmp_path)
    custom = tmp_path / "custom.toml"
    custom.write_text("interval = 11\nwindow = 3\n", encoding="utf-8")

    monkeypatch.setenv("CRYSPIKE_CONFIG", str(custom))
    cfg = CryspikeConfig.from_sources()
    assert cfg.interval == 11
    assert cfg.window == 3

    cli_custom = tmp_path / "cli.toml"
    cli_custom.write_text("interval = 13\n", encoding="utf-8")
    cfg_cli = CryspikeConfig.from_sources(Namespace(config=str(cli_custom)))
    assert cfg_cli.interval == 13


def test_missing_explicit_config_raises_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    with pytest.raises(CryspikeConfigError, match="not found"):
        CryspikeConfig.from_sources(Namespace(config=str(tmp_path / "missing.toml")))


def test_blank_explicit_config_path_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    with pytest.raises(CryspikeConfigError, match="config path"):
        CryspikeConfig.from_sources(Namespace(config="   "))


def test_cli_empty_string_clears_toml_webhook_and_log_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    (tmp_path / "cryspike.toml").write_text(
        'webhook_url = "https://example.com/hook"\nlog_file = "/tmp/a.log"\n',
        encoding="utf-8",
    )
    cfg = CryspikeConfig.from_sources(Namespace(webhook="", log_file=""))
    assert cfg.webhook_url is None
    assert cfg.log_file is None


def test_blank_daemon_env_is_ignored_while_invalid_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    monkeypatch.setenv("CRYSPIKE_DAEMON", "   ")
    cfg = CryspikeConfig.from_sources()
    assert cfg.daemon is False

    monkeypatch.setenv("CRYSPIKE_DAEMON", "0")
    assert CryspikeConfig.from_sources().daemon is False

    monkeypatch.setenv("CRYSPIKE_DAEMON", "maybe")
    with pytest.raises(CryspikeConfigError, match="CRYSPIKE_DAEMON"):
        CryspikeConfig.from_sources()


def test_csv_exclusions_are_parsed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sandbox_config(monkeypatch, tmp_path)
    monkeypatch.setenv("CRYSPIKE_EXCLUDE_PROCESSES", " blender, OBS ,, ")
    cfg = CryspikeConfig.from_sources()
    assert cfg.exclude_processes == ["blender", "OBS"]


@pytest.mark.parametrize(
    "content",
    [
        "interval = 0\n",
        "interval = true\n",
        "window = -1\n",
        "window = false\n",
        "gpu = -2\n",
        "gpu_threshold = 101\n",
        "cpu_idle = true\n",
        "unknown_setting = true\n",
        "exclude_processes = [1, 2]\n",
        'log_file = "   "\n',
        'daemon = "yes"\n',
        "not valid toml = [\n",
    ],
)
def test_invalid_toml_values_are_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    (tmp_path / "cryspike.toml").write_text(content, encoding="utf-8")
    with pytest.raises(CryspikeConfigError):
        CryspikeConfig.from_sources()


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com/hook",
        "not-a-url",
        "https:///missing-host",
        "https://user:pass@example.com/hook",
        "https://example.com:99999/hook",
        "https://example.com/hook\r\nX-Injected: 1",
        "https://example.com/has space",
        "",
    ],
)
def test_non_https_or_invalid_webhook_is_rejected(value: str) -> None:
    cfg = CryspikeConfig(webhook_url=value)
    with pytest.raises(CryspikeConfigError):
        cfg.validate()
    with pytest.raises(CryspikeConfigError):
        validate_webhook_url(value)


def test_webhook_env_rejects_newline_injection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    monkeypatch.setenv("CRYSPIKE_WEBHOOK", "https://example.com/hook\n")
    with pytest.raises(CryspikeConfigError):
        CryspikeConfig.from_sources()


def test_redact_webhook_url_hides_path_and_token() -> None:
    assert redact_webhook_url(None) == "none"
    assert (
        redact_webhook_url("https://discord.com/api/webhooks/12345/secret-token")
        == "https://discord.com/<redacted>"
    )
    assert (
        redact_webhook_url("https://hooks.example.com:8443/services/T00/B00/XXX")
        == "https://hooks.example.com:8443/<redacted>"
    )


def test_bad_environment_number_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sandbox_config(monkeypatch, tmp_path)
    monkeypatch.setenv("CRYSPIKE_WINDOW", "many")
    with pytest.raises(CryspikeConfigError, match="CRYSPIKE_WINDOW"):
        CryspikeConfig.from_sources()
