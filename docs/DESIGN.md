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
  UTC, and counting from the UTC date would make the follow-up a day early.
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
