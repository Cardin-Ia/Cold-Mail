# Design notes

The reasoning behind each decision in this project: what was chosen, why, and what
it costs. The README has the short version.

## 1. Secrets and configuration

**Decision.** All settings come from environment variables, loaded from a `.env` file
in development. `.env.example` lists every setting with secrets left blank and is
committed; `.env` is not. The `.gitignore` was the first file in the first commit.

**Why.**
- A secret that is committed once stays in the git history even after it is deleted.
  Ignoring `.env`, `secrets/`, `token.json` and `credentials*.json` *before* any of
  them exist means there is never a commit where one could slip in.
- `.env.example` is documentation that can't go stale silently: the app reads exactly
  these names, so a new setting means a new line here.
- Settings in the environment rather than in code is the
  [twelve-factor](https://12factor.net/config) convention: the same code runs as the
  public demo and on my laptop with real data, and only the environment differs.

**Which secret actually matters.** Google treats the client secret of a *desktop*
OAuth client as not truly confidential, since it ships inside installed apps. The
real secret is the token file written after you log in: its refresh token grants
read access to the mailbox until revoked. It is saved under `secrets/` (gitignored)
with owner-only file permissions.

## 2. Dependencies are split by what needs them

`requirements.txt` holds only what the web app needs, and it is all the public
demo installs. The Google client libraries live in `requirements-gmail.txt`, which
you install on your own machine. So the deployed demo doesn't just *avoid* calling
Gmail: it doesn't have the code to do it. `requirements-dev.txt` adds pytest and
ruff on top. Versions are pinned so a deploy installs exactly what was tested.

## 3. The rules are pure functions

**Decision.** `tracker/status.py` holds every rule: how a thread becomes *replied*,
*bounced* or *no reply*, the follow-up date, and the daily summary. It never touches
the database, the network or the clock. Even "today" is passed in as an argument.

**Why.** The rules are the part most likely to be wrong in subtle ways, so they
need the most tests, and pure functions are the cheapest thing to test: 44 tests
run in well under a second with no setup. Passing "today" in, instead of calling
`date.today()` inside, means a test can ask "what does this look like on day 8?"
without faking the system clock.

### How status is decided

A thread's later messages decide the status of the cold email that started it.

| Rule | How it's detected | Why that way |
|---|---|---|
| A message is mine | Gmail's `SENT` label | Comparing From addresses breaks with aliases and with Gmail ignoring dots in addresses. |
| Bounced | From `mailer-daemon`/`postmaster`, an `X-Failed-Recipients` header, or an RFC 3464 delivery report | Different mail servers bounce differently; any one signal is enough. |
| Auto-reply (ignored) | RFC 3834 `Auto-Submitted` header with any value except `no`, plus older `X-Autoreply`/`Precedence: auto_reply` | An out-of-office message is not a person replying; you still need to follow up. |
| Replied | Any other message from someone else | A colleague answering for the person you emailed still counts. |
| Belongs to this email | Its `In-Reply-To`/`References` headers list the original's Message-ID | Gmail can group separate emails with the same subject ("Internship inquiry") into one thread; without this check, one reply could mark ten emails as replied. |

**Precedence: replied > bounced > no reply.** If you emailed two people and one
address bounced but the other person answered, the email worked.

### Follow-up dates and time zones

- Timestamps are stored in UTC; "which day" questions are answered in your
  timezone. An email sent at 8:30 pm in California is already the next day in
  UTC, and counting from the UTC date would make the follow-up a day late.
- The follow-up date adds 7 **calendar days** to the local send date, not 168
  hours to the timestamp. The test `test_daylight_saving_change_does_not_shift_the_follow_up`
  shows the bug that avoids: an email sent the night clocks spring forward would
  get a follow-up one day late.
- The follow-up date is computed, never stored, so it can't disagree with the
  send date, and changing `FOLLOW_UP_DAYS` updates every row at once.
- Day 7 is **due**, day 8 onward is **overdue**. Off-by-one mistakes live at
  boundaries, so the tests check days 6, 7 and 8 explicitly.

### Company names

`jane@jobs.acme.com` becomes "Acme": take the label before the domain suffix,
handling two-label suffixes like `.co.uk`. Personal providers (gmail.com…) show
the domain because there is no company to guess. It's a heuristic and the tests
document exactly what it does; a perfect answer would need the Public Suffix
List and still couldn't turn `jpmchase.com` into "JPMorgan Chase".

## 4. Storage: SQLite, one table, plain SQL

**SQLite.** The whole database is one file, there is no server to run, and Python
ships with the driver. For one person adding ~10 rows a day (about 3,650 a year)
it is far more than enough.

**No ORM.** Two tables and about ten queries, all in `tracker/db.py`. Writing the
SQL by hand keeps every query visible. An ORM such as SQLAlchemy pays off with many
tables, relationships and migrations; this project has none of those yet.

**One `emails` table, no separate `companies` or `contacts`.** Nothing is stored
about a company except its name, so a second table would only add a join. If
company-level data appears (notes, application status), splitting it out is a
straightforward migration. Until then, YAGNI.

**The database guards its own invariants.** Two `CHECK` constraints:
`status` must be one of the three values, and `status_changed_at` is set exactly
when the status isn't `no_reply`. A bug in Python can't store "replied" without a
reply time; SQLite refuses the write.

**Sync is idempotent.** `gmail_message_id` is `UNIQUE` and inserts use
`ON CONFLICT DO NOTHING`, so running sync twice, or crashing halfway and running
again, never duplicates a row.

**Timestamps are UTC text** like `2026-12-08T17:04:00Z`. SQLite has no date type;
this format sorts correctly as a string and SQLite's date functions understand it.

**SQL injection.** Every value is passed as a parameter (`?` or `:name`). The
one place SQL is assembled, the optional `WHERE` for filters, joins fixed fragments
only. There is a test that searches for `'; DROP TABLE emails; --`.

**Search escapes LIKE wildcards.** `%` and `_` are wildcards inside `LIKE`, so a
search for "100%" would otherwise match "1000". The search text is escaped and
the query uses `ESCAPE '\'`.

## 5. Demo data

- **Invented companies on `.example` addresses.** RFC 2606 reserves `.example`
  for documentation, so no mail can ever be delivered to a demo address, and
  nothing in a screenshot belongs to a real person.
- **Generated relative to now, not fixed dates.** Fixed dates would make the demo
  look abandoned a month later: everything overdue, no replies today. The tests
  open the demo at 12:30 am, 9 am and 11:54 pm, today and 200 days from now, and
  check that every summary box has something in it.
- **Seeded randomness.** `random.Random(61)` gives varied-looking data that is the
  same on every start, which keeps screenshots and bug reports reproducible.
- **Demo company names go through the same `company_from_email` heuristic** as
  real data, so the demo shows what the real app would show.

## 6. Configuration is validated at startup

Settings are a pydantic-settings class, so a typo such as `TIMEZONE=Mars/Olympus`
or `APP_MODE=prod` stops the app immediately with a clear message, instead of
failing later in a confusing place. `APP_MODE` defaults to `demo`: an
unconfigured deploy shows fake data, never real data. The Google client secret is
a `SecretStr`, so printing the settings shows `**********` instead of the secret.
