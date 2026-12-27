import logging
from typing import Any
from unittest.mock import MagicMock
from urllib.request import Request

import pytest

from cryspike import __version__
from cryspike.alerter import (
    _payload_for_url,
    alert,
    format_discord_embed,
    format_text_message,
    send_webhook,
)


def test_discord_payload_truncates_process_field() -> None:
    processes = [
        {"pid": index, "name": "a-very-long-process-name" * 8, "used_memory_mb": 64}
        for index in range(50)
    ]
    payload = format_discord_embed(0, 99.5, processes, cpu_util=3.2)
    assert payload["allowed_mentions"] == {"parse": []}
    fields = payload["embeds"][0]["fields"]
    assert fields[2] == {"name": "CPU Utilization", "value": "3.2%", "inline": True}
    assert fields[3]["value"]
    assert len(fields[3]["value"]) <= 1000


def test_text_webhook_payload_contains_processes_and_sanitizes_newlines() -> None:
    payload = format_text_message(
        1,
        91.0,
        [{"pid": 12, "name": "python\r\nFAKE LINE\t`cmd`", "used_memory_mb": 512}],
        cpu_util=4.5,
    )
    text = payload["text"]
    assert "GPU: 1" in text
    assert "CPU: 4.5%" in text
    assert "PID 12 | python FAKE LINE 'cmd' | 512 MB" in text
    assert "heuristic signal only" in text


def test_empty_process_list_explains_nvml_visibility_limitation() -> None:
    payload = format_text_message(0, 95.0, [])
    assert "visibility may be limited by driver or permissions" in payload["text"]


@pytest.mark.parametrize(
    "url",
    [
        "https://discord.com/api/webhooks/1/tok",
        "https://discordapp.com/api/webhooks/1/tok",
        "https://ptb.discord.com/api/webhooks/1/tok",
        "https://canary.discord.com/api/webhooks/1/tok",
    ],
)
def test_discord_subdomains_receive_embed_payload(url: str) -> None:
    payload = _payload_for_url(url, 0, 95.0, [])
    assert "embeds" in payload
    assert "text" not in payload


def test_non_discord_hosts_receive_text_payload() -> None:
    payload = _payload_for_url("https://hooks.slack.com/services/T/B/X", 0, 95.0, [])
    assert "text" in payload
    assert "embeds" not in payload


def test_http_webhook_is_rejected_before_network_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network should not be called for HTTP URLs.")

    monkeypatch.setattr("cryspike.alerter.urlopen", unexpected_call)
    assert send_webhook("http://example.com/hook", {"text": "test"}) is False
    assert send_webhook("https://example.com:99999/hook", {"text": "test"}) is False
    assert send_webhook("https://example.com/hook\n", {"text": "test"}) is False


def test_https_webhook_posts_json(monkeypatch: pytest.MonkeyPatch) -> None:
    response = MagicMock()
    response.status = 204
    response.__enter__.return_value = response
    calls: list[tuple[Request, int]] = []

    def fake_urlopen(request: Request, timeout: int) -> Any:
        calls.append((request, timeout))
        return response

    monkeypatch.setattr("cryspike.alerter.urlopen", fake_urlopen)
    assert send_webhook("https://example.com/hooks/abc", {"text": "hello"}) is True
    assert calls[0][1] == 10
    assert calls[0][0].get_header("Content-type") == "application/json"
    assert calls[0][0].get_header("User-agent") == f"Cryspike/{__version__}"


def test_webhook_network_error_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_urlopen(request: Request, timeout: int) -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr("cryspike.alerter.urlopen", failing_urlopen)
    assert send_webhook("https://example.com/hooks/abc", {"text": "hello"}) is False


def test_alert_console_quiet_and_webhook_paths(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def fake_send(url: str, payload: dict[str, Any]) -> bool:
        sent.append((url, payload))
        return True

    monkeypatch.setattr("cryspike.alerter.send_webhook", fake_send)

    with caplog.at_level(logging.INFO):
        alert(
            gpu_idx=0,
            gpu_util=97.0,
            processes=[{"pid": 5, "name": "miner", "used_memory_mb": 256}],
            webhook_url="https://canary.discord.com/api/webhooks/1/secret",
            quiet=False,
            cpu_util=2.5,
        )
    out = capsys.readouterr().out
    assert "GPU 0 | Utilization 97.0% | CPU 2.5%" in out
    assert "PID 5 | miner | 256 MB" in out
    assert len(sent) == 1
    assert "embeds" in sent[0][1]
    assert "secret" not in caplog.text

    monkeypatch.setattr("cryspike.alerter.send_webhook", lambda url, payload: False)
    with caplog.at_level(logging.WARNING):
        alert(
            gpu_idx=1,
            gpu_util=92.0,
            processes=[],
            webhook_url="https://hooks.slack.com/services/a/b/c",
            quiet=True,
            cpu_util=1.0,
        )
    assert capsys.readouterr().out == ""
    assert "CRYSPIKE ALERT" in caplog.text
    assert "not delivered" in caplog.text
