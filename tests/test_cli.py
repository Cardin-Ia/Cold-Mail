"""The command line: argument checks and the repeating sync loop (no Gmail needed)."""

import pytest

from tracker import __main__ as cli
from tracker.config import Settings
from tracker.sync import SyncReport


def test_sync_every_rejects_nonsense_intervals():
    for bad in ("0", "-5", "abc", "100000"):
        with pytest.raises(SystemExit):
            cli.main(["sync", "--every", bad])


def test_repeated_sync_survives_a_failed_run_and_stops_on_ctrl_c(monkeypatch, capsys):
    calls = []

    def fake_sync_once(settings, *, can_sign_in):
        calls.append(can_sign_in)
        if len(calls) == 2:
            raise ConnectionError("network is down")
        return SyncReport(new_emails=["jane@acme.example"])

    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "sync_once", fake_sync_once)
    exit_code = cli.sync_repeatedly(Settings(_env_file=None), 15, sleep=fake_sleep)

    assert exit_code == 0
    assert calls == [True, False, False]  # only the first run may open a sign-in page
    assert sleeps == [900, 900, 900]
    output = capsys.readouterr()
    assert output.out.count("1 new, 0 status changes") == 2
    assert "sync failed: ConnectionError('network is down')" in output.err
