import pytest
from pydantic import ValidationError

from tracker.config import Mode, Settings


def test_defaults_to_demo_mode_so_an_unconfigured_deploy_shows_fake_data(monkeypatch):
    monkeypatch.delenv("APP_MODE", raising=False)
    assert Settings(_env_file=None).app_mode is Mode.DEMO


def test_environment_variables_are_read(monkeypatch):
    monkeypatch.setenv("APP_MODE", "gmail")
    monkeypatch.setenv("FOLLOW_UP_DAYS", "5")
    settings = Settings(_env_file=None)
    assert (settings.app_mode, settings.follow_up_days) == (Mode.GMAIL, 5)


@pytest.mark.parametrize("name, value", [("TIMEZONE", "Mars/Olympus"), ("APP_MODE", "prod")])
def test_bad_settings_fail_at_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_client_secret_is_hidden_when_printed(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "shh")
    assert "shh" not in repr(Settings(_env_file=None))


def test_allowed_hosts_are_normalized(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", " My-Laptop.tail1234.ts.net, other.example ,")
    settings = Settings(_env_file=None)
    assert settings.extra_hosts == ["my-laptop.tail1234.ts.net", "other.example"]


@pytest.mark.parametrize(
    "value", ["*", "*.ts.net", "https://laptop.ts.net", "laptop.ts.net:8000", "a/b"]
)
def test_allowed_hosts_must_be_plain_host_names(monkeypatch, value):
    # "*" would switch the localhost-only protection off entirely.
    monkeypatch.setenv("ALLOWED_HOSTS", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_no_extra_hosts_by_default(monkeypatch):
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
    assert Settings(_env_file=None).extra_hosts == []
