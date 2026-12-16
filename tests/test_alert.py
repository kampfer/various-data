"""邮件告警按运行模式分流测试。"""

from __future__ import annotations

import smtplib
from email import message_from_string
from email.header import decode_header, make_header

from scheduler.alert import Notifier
from scheduler.config import SmtpSettings
from scheduler.registry import CATCHUP_BACKFILL, JobSpec


def _smtp() -> SmtpSettings:
    return SmtpSettings(
        host="smtp.example.com",
        port=465,
        use_ssl=True,
        username="sender@example.com",
        password="secret",
        recipients=("receiver@example.com",),
    )


def _spec() -> JobSpec:
    return JobSpec(
        id="sina_news",
        name="新浪财经快讯",
        cron={"minute": 0},
        catchup=CATCHUP_BACKFILL,
        func=lambda: None,
        max_attempts=3,
        retry_interval_seconds=300,
    )


def test_dev_mode_does_not_send_email(monkeypatch) -> None:
    def fail_if_called(*args, **kwargs):
        raise AssertionError("dev 模式不应连接 SMTP")

    monkeypatch.setattr(smtplib, "SMTP_SSL", fail_if_called)
    notifier = Notifier(_smtp(), mode="dev")

    result = notifier.notify_stopped("dev", "收到退出信号")

    assert result.ok is False
    assert "dev" in (result.error or "")
    assert "不发送邮件告警" in (result.error or "")


def test_pro_mode_sends_email_with_mode_in_subject(monkeypatch) -> None:
    sent: dict[str, object] = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent["host"] = host

        def login(self, username, password):
            pass

        def sendmail(self, sender, recipients, message):
            sent["message"] = message

        def quit(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    notifier = Notifier(_smtp(), mode="pro")
    run = {
        "scheduled_at": "2026-01-01T10:00:00+08:00",
        "trigger_kind": "schedule",
        "attempt": 3,
        "max_attempts": 3,
    }

    result = notifier.notify_failure(_spec(), run, "boom", True, None)

    assert result.ok is True
    message = sent["message"]
    assert isinstance(message, str)
    parsed = message_from_string(message)
    subject = str(make_header(decode_header(str(parsed["Subject"]))))
    payload = parsed.get_payload(decode=True).decode("utf-8")
    assert "[various-data][pro][失败]" in subject
    assert "运行模式: pro" in payload


def test_pro_mode_without_smtp_reports_not_configured() -> None:
    notifier = Notifier(None, mode="pro")

    result = notifier.send("subject", "body")

    assert result.ok is False
    assert result.error == "SMTP 未配置"
