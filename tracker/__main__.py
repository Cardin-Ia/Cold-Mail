"""Command line: python -m tracker auth | sync | summary | serve"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime

from tracker import db
from tracker.config import Mode, Settings
from tracker.status import daily_summary, local_date


def cmd_auth(settings: Settings, _args: argparse.Namespace) -> int:
    from tracker import gmail  # imported here so `serve` works without Google's libraries

    try:
        gmail.login(settings)
    except gmail.ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Read-only Gmail access saved to {settings.google_token_path}")
    return 0


def cmd_sync(settings: Settings, args: argparse.Namespace) -> int:
    if args.every:
        return sync_repeatedly(settings, args.every)
    report = sync_once(settings, can_sign_in=True)
    if report is None:
        return 1
    print(
        f"Synced: {len(report.new_emails)} new cold emails, "
        f"{len(report.status_changes)} status changes, "
        f"{report.threads_checked} threads checked."
    )
    for address, status in report.status_changes:
        print(f"  {address}: {status.value.replace('_', ' ')}")
    if settings.app_mode is Mode.DEMO:
        print("Note: APP_MODE is demo, so the web app shows fake data. Set APP_MODE=gmail in .env.")
    print()
    return cmd_summary(settings, args)


def sync_once(settings: Settings, *, can_sign_in: bool):
    """One sync. Returns its report, or None if it couldn't run (a message says why).

    With `can_sign_in`, an expired or missing token opens the browser to sign in.
    Without it (repeated syncs while you may be away), it says what to run instead:
    a sign-in page would wait forever for someone to click.
    """
    from tracker import gmail  # here so `serve` works without Google's libraries
    from tracker.sync import sync

    try:
        try:
            creds = gmail.load_credentials(settings)
        except gmail.LoginRequired as exc:
            if not can_sign_in:
                print(f"{exc} Run `python -m tracker auth` to sign in again.", file=sys.stderr)
                return None
            print(f"{exc} Opening your browser to sign in…")
            creds = gmail.login(settings)
    except gmail.ConfigError as exc:
        print(exc, file=sys.stderr)
        return None

    with db.session(settings.database_path) as conn:
        return sync(
            gmail.GmailClient(creds),
            conn,
            query=settings.gmail_query,
            now=datetime.now(UTC),
            lookback_days=settings.sync_lookback_days,
        )


def sync_repeatedly(settings: Settings, minutes: int, sleep=time.sleep) -> int:
    """Sync now and then every `minutes` minutes, until Ctrl+C.

    Keeps the app current while it's open on your phone. A failed run (network
    down, Gmail hiccup, expired sign-in) is reported and the next one tries again.
    """
    print(f"Syncing every {minutes} minutes. Press Ctrl+C to stop.")
    first = True
    try:
        while True:
            started = datetime.now()
            try:
                report = sync_once(settings, can_sign_in=first)
            except Exception as exc:  # one bad run must not end the loop
                print(f"{started:%H:%M} sync failed: {exc!r}", file=sys.stderr)
            else:
                if report is not None:
                    print(
                        f"{started:%H:%M} {len(report.new_emails)} new, "
                        f"{len(report.status_changes)} status changes"
                    )
            first = False
            sleep(minutes * 60)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


def cmd_summary(settings: Settings, _args: argparse.Namespace) -> int:
    tz = settings.tz
    today = local_date(datetime.now(UTC), tz)
    with db.session(settings.database_path) as conn:
        s = daily_summary(db.list_emails(conn), today, tz, settings.follow_up_days)

    def names(emails) -> str:
        return ", ".join(f"{e.contact_name or e.contact_email} ({e.company})" for e in emails)

    print(f"Summary for {today:%A, %b %d}")
    print(f"  Replies today ({len(s.replies_today)}): {names(s.replies_today) or '-'}")
    print(f"  Follow up today ({len(s.due_today)}): {names(s.due_today) or '-'}")
    print(f"  Overdue ({len(s.overdue)}): {names(s.overdue[:10]) or '-'}")
    rate = "-" if s.reply_rate is None else f"{s.reply_rate:.0%}"
    print(
        f"  Sent today: {s.sent_today} · reply rate {rate} ({s.replied} of {s.total - s.bounced})"
    )
    return 0


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    # Always 127.0.0.1: only this computer can connect. The public demo is
    # started by the host's own command instead (see render.yaml).
    print(f"Open http://localhost:{args.port}  (mode: {settings.app_mode.value})")
    uvicorn.run("tracker.main:app", host="127.0.0.1", port=args.port, reload=args.reload)
    return 0


def minutes_type(text: str) -> int:
    minutes = int(text)
    if not 1 <= minutes <= 24 * 60:
        raise argparse.ArgumentTypeError("must be between 1 and 1440 minutes")
    return minutes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracker", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("auth", help="sign in to Gmail (read-only) and save the token")
    sync_cmd = commands.add_parser(
        "sync", help="import new cold emails, replies and bounces from Gmail"
    )
    sync_cmd.add_argument(
        "--every",
        type=minutes_type,
        metavar="MINUTES",
        help="keep running and sync again every MINUTES minutes (Ctrl+C to stop)",
    )
    commands.add_parser("summary", help="print today's replies and follow-ups")
    serve = commands.add_parser("serve", help="run the web app on http://localhost")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true", help="restart when code changes")

    args = parser.parse_args(argv)
    handler = {"auth": cmd_auth, "sync": cmd_sync, "summary": cmd_summary, "serve": cmd_serve}
    return handler[args.command](Settings(), args)


if __name__ == "__main__":
    sys.exit(main())
