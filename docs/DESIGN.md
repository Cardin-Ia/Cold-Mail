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

## 4. Storage: SQLite and plain SQL

**SQLite.** The whole database is one file, there is no server to run, and Python
ships with the driver. For one person adding ~10 rows a day (about 3,650 a year)
it is far more than enough.

**No ORM.** Three tables and about fifteen queries, all in `tracker/db.py`. Writing the
SQL by hand keeps every query visible. An ORM such as SQLAlchemy pays off with many
tables, relationships and migrations; this project has none of those yet.

**One `emails` table, no separate `companies` or `contacts`.** Nothing is stored
about a company except its name, so a second table would only add a join. If
company-level data appears (notes, application status), splitting it out is a
straightforward migration. Until then, YAGNI.

**Conversations go in a second table, `messages`.** One row per message shown in
an email's detail view: the email itself, replies, follow-ups, auto-replies and
bounce notices, each with a `kind` and its text. The key is
`(email_id, gmail_message_id)` rather than the Gmail ID alone, because Gmail can
put two of your cold emails in one thread, and a bounce notice without reply
headers belongs to both. `REFERENCES emails (id)` is enforced: SQLite only checks
foreign keys after `PRAGMA foreign_keys = ON`, which `connect()` runs.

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
- **Every email has a made-up conversation** that matches its status: a reply at
  the moment it "replied" (quoting the original the way Gmail does), a bounce
  notice for bounced ones, and an occasional out-of-office. They're generated
  after the statuses, from a separate random stream per email, so adding them
  couldn't change which emails are overdue or replied.

## 6. Configuration is validated at startup

Settings are a pydantic-settings class, so a typo such as `TIMEZONE=Mars/Olympus`
or `APP_MODE=prod` stops the app immediately with a clear message, instead of
failing later in a confusing place. `APP_MODE` defaults to `demo`: an
unconfigured deploy shows fake data, never real data. The Google client secret is
a `SecretStr`, so printing the settings shows `**********` instead of the secret.

## 7. The API

| Endpoint | Purpose |
|---|---|
| `GET /api/emails?status=&q=&follow_up=` | The table: newest first, filtered by status, search text and follow-up state |
| `GET /api/emails/{id}` | One email with its conversation, for the detail view |
| `GET /api/summary` | The daily summary: replies today, follow-ups due today and overdue, totals |
| `GET /api/health` | For uptime checks |
| `GET /docs` | Interactive API docs that FastAPI generates from the type hints |

**FastAPI over Flask.** Query parameters are typed, so `?status=ghosted` or a
201-character search is rejected with a 422 before any of my code runs, and the
response models double as documentation at `/docs`. Flask would work; this gets
validation and docs from the type hints for free.

**Plain `def` endpoints, not `async def`.** `sqlite3` blocks while it reads.
FastAPI runs `def` endpoints in a thread pool so a slow query can't stall the
server; an `async def` that blocks would freeze every request.

**An app factory, `create_app(settings, clock)`.** Tests build an app with their
own settings and a clock frozen at 10 am on Dec 8, so "today" is predictable.
Production uses the defaults. This is dependency injection without a framework.

**Read-only by design.** No endpoint writes. Data only enters through the sync
command on your own machine, which keeps the public demo safe to leave open.

**The quoted part of a reply is split off when it's served, not when it's
stored.** Replies end with the whole conversation so far ("On Mon, Dec 1, … wrote:"
and `>` lines). `split_quoted()` finds that marker and the API returns `body` and
`quoted` separately; the page folds `quoted` away. It's a heuristic, so the stored
text stays complete and the rule can improve without re-syncing. When it's unsure
(answers written between quoted lines) it hides nothing.

**API responses are `Cache-Control: no-store`.** They now contain email text,
which shouldn't sit in the browser's disk cache, and the data should never be stale.

**Follow-up state is filtered in Python, not SQL.** It depends on today's date
in your timezone, which SQLite doesn't know about. At a few thousand rows, filtering
in Python is instant; with millions I'd store the follow-up date as a column.

### Two modes, and what keeps them apart

- **Demo mode** builds a throwaway database in a temporary file, never at
  `DATABASE_PATH`, and rebuilds it when the date changes so "replies today" stays
  true on a server that runs for weeks. A test checks the real database file is
  never created in demo mode.
- **Gmail mode** adds Starlette's `TrustedHostMiddleware`: any request not
  addressed to `localhost`/`127.0.0.1` gets a 400. If the server were accidentally
  started on `0.0.0.0` or behind a tunnel, real data still wouldn't be served. It
  also stops DNS rebinding, where a web page points its own domain at 127.0.0.1 to
  read servers on your machine. `ALLOWED_HOSTS` can add exact names (for the phone
  setup in section 11), but never wildcards: `*` would switch the check off, so
  the setting refuses it.

### Security headers

Every page gets a `Content-Security-Policy` that only allows this site's own
scripts and styles. The front end already never inserts text as HTML, so this is
a second layer: even if an XSS bug slipped in, an injected inline script would be
blocked. `/docs` is exempt because Swagger UI loads from a CDN.
`X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` are cheap
extras.

### A bug worth remembering

The first version defined the `Conn` dependency type inside `create_app`. With
`from __future__ import annotations`, FastAPI resolves type hints by name in the
module's global scope, couldn't find `Conn`, and silently treated `conn` as a
required query parameter: every endpoint returned 422. The API tests caught it
immediately, and the fix (module-level dependency reading from `app.state`) is the
idiomatic FastAPI pattern anyway.

## 8. The front end

**Plain HTML, CSS and JavaScript, no framework or build step.** The page is one
table, four summary cards, a search box and filter tabs: about 250 lines of
JavaScript. React would add a Node toolchain, a bundler and a second deploy
artifact without adding a feature. The same FastAPI process serves the API and
the page, so there's one thing to run and one thing to deploy. Plain DOM code is
also easy for a reviewer to read top to bottom.

**Untrusted text never becomes HTML.** Names and subjects come from email headers,
which anyone can write. Every value goes onto the page through `textContent` (via a
tiny `el()` helper), so `<img src=x onerror=alert(1)>` in a subject shows up as
text. The Content-Security-Policy header is the backup.

**Date-only strings are parsed by hand.** `new Date("2026-12-08")` means midnight
*UTC*, which in California is still Dec 7, so every date would display a day
early. `parseDay()` builds the date from its parts instead.

**Search is debounced and stale responses are cancelled.** Requests wait for a
250 ms pause in typing instead of firing on every keystroke. Each new request
aborts the previous one with an `AbortController`: otherwise a slow answer for
"acm" could arrive after the answer for "acme" and overwrite it.

**Filters live in the URL** (`?status=replied&q=acme`), so a filtered view survives
a reload and can be bookmarked. `history.replaceState` updates it without
adding a history entry for every keystroke.

**Clicking an email opens its conversation** in a native `<dialog>`: the email you
sent, then each reply, follow-up, auto-reply or bounce, oldest first. `showModal()`
gives a focus trap, Escape to close and an inert page behind it for free; on a
phone it fills the screen. The open email is in the URL too (`?email=12`). Email
text is plain text in a `white-space: pre-wrap` block, inserted with
`textContent` like everything else: line breaks show, nothing is parsed as HTML.

**The summary cards are also filters.** Clicking "Overdue follow-ups" shows just
those rows, which turns the summary into a to-do list.

**Installable on a phone, without an App Store.** A web app manifest, a
home-screen icon and theme colors let it be added to an iPhone's home screen
(Safari → Share → Add to Home Screen) and open full screen like an app. There is
deliberately **no service worker**. Its offline cache is the usual reason an
installed web app keeps showing old code. Instead the page, script and styles are
served with `Cache-Control: no-cache`, which means "check with the server first"
(a tiny 304 when nothing changed), so each launch runs the latest deploy. Data is
`no-store`. The trade-off is no offline mode, which an app about today's replies
doesn't need.

**The data refreshes itself.** An installed app can sit in the background for
days, and it has no reload button or pull-to-refresh. The page reloads its data
when it comes back to the screen (if it's over a minute old), every 5 minutes
while visible, and from a Refresh link. In real-data mode the header also says
when `sync` last ran, because the page can't fetch from Gmail itself.

**Accessibility basics.** Real `<button>`s with `aria-pressed` for the toggles, a
label on the search box, `<th scope="col">`, visible focus outlines, a live region
announcing the result count, and status shown as text, not color alone.
Light and dark themes follow the system setting through CSS variables.

## 9. Gmail sync

### Least privilege

- **Scope: `gmail.readonly`.** The code can read mail but has no permission to
  send, change or delete anything, so even a bug can't touch the mailbox.
  `_check_read_only` refuses a saved token that grants anything broader.
- **Bodies only for your cold email threads.** Single messages (new sent mail,
  bounce notices) are read with `format=metadata` and a fixed list of headers.
  Only threads that one of your cold emails started are read with `format=full`,
  for the detail view; the rest of the inbox is only ever listed by ID. The text
  is stored in the local SQLite file (gitignored), never in the public demo.
  Showing conversations needed the bodies; the scope didn't change, since
  `gmail.readonly` covers both.
- **Gmail code lives only in the CLI.** `tracker/gmail.py` is the only module that
  imports Google's libraries, and only `python -m tracker auth|sync` imports it.
  The web app never does, and the demo deploy doesn't even install them.

### OAuth, locally

`InstalledAppFlow.run_local_server(port=0)` is Google's flow for desktop apps: it
opens the browser, the user approves read-only access, and a temporary server on
a random localhost port receives the authorization code. The token is written to
`secrets/token.json` with `0600` permissions (owner read/write only).

The client ID and secret come from `.env` and are passed with
`from_client_config`, so there is no `credentials.json` file to accidentally
commit.

**Gotcha: tokens expire after 7 days in "Testing" mode.** Publishing an app that
uses a restricted scope like `gmail.readonly` means going through Google's
verification for restricted scopes, so a personal project stays in Testing
status, where Google expires the authorization 7 days after consent. `load_credentials` catches the `RefreshError`
and `sync` simply opens the browser to sign in again. For a personal tool that's
the right trade-off; a product for other users would need Google's verification.

### One sync run

1. **New cold emails.** List sent messages matching `GMAIL_QUERY` since the last
   run. A message counts as a cold email when it starts a new conversation (no
   `In-Reply-To` or `References`) and isn't addressed to yourself.
2. **Threads with new incoming mail.** List incoming messages since the last run.
   Listing returns only IDs, so it's cheap even with a busy inbox, and only threads
   we track are fetched in full.
3. **Re-read those threads** (one request each, with bodies): re-decide each
   email's status with the pure rules from `status.py`, and save its conversation.
   Emails whose conversation was never saved (synced by an older version) are
   fetched once here too, so upgrading needs no migration step.
4. **Bounces filed outside the thread** are matched by the `X-Failed-Recipients`
   address, within 3 days of sending.

So a run costs roughly one request per new email plus one per tracked thread
with new mail, not one per tracked email.

**Why not Gmail's `history.list`?** It's Google's official incremental sync, but
history is only guaranteed for about a week, and after that you need a full
resync anyway. Date-bounded search is simpler and fast enough at ~10 emails a day.

**Dates sent to Gmail are epoch seconds.** Google documents that a search like
`after:2026/12/08` means midnight *Pacific* time, whatever your timezone, while
`after:1796716800` names one exact moment (that same midnight, as epoch seconds). Each run also starts an hour before the
previous one ended, in case mail was indexed late.

**Idempotent and atomic.** Inserts skip known message IDs, so re-reading the
overlap is harmless. The whole run is one SQLite transaction: if it crashes
halfway, nothing is saved, the "last sync" time isn't advanced, and the next run
simply redoes the work.

**Statuses only move forward** (`merge_outcome`): no reply → bounced → replied.
Deleting a reply in Gmail doesn't make it "no reply" again, and a bounce matched
by address survives the thread being re-checked later.

### Parsing details that matter

- **Which messages are mine:** Gmail's `SENT` label, not the From address.
- **Unsent drafts** (`DRAFT` label) in a thread are ignored. Without that, a
  follow-up you're still writing would count as a reply. A test removes the rule
  and confirms the test fails without it.
- **Send time is `internalDate`**, Gmail's own timestamp, not the `Date` header,
  which the sending program controls.
- **Addresses go through `email.utils.getaddresses`**, because `"Doe, Jane"
  <jane@acme.com>` contains a comma and naive splitting breaks it.
- **Encoded subjects** like `=?UTF-8?B?Q2Fmw6k=?=` are decoded to "Café".
- **The user's query is parenthesized** before adding `after:`, so
  `subject:a OR subject:b` can't swallow the date condition.
- **Bodies are a tree of MIME parts.** `extract_text()` walks it and keeps the
  `text/plain` parts, falling back to the HTML part converted to text with the
  standard library's `HTMLParser` (scripts and styles dropped, a line break per
  `<div>` the way Gmail writes lines). Attachments and the copy of your email
  inside a bounce notice are skipped. Gmail returns the bytes in the sender's
  charset, so they're decoded with the declared charset, falling back to UTF-8
  with replacement characters rather than crashing. Text is capped at 20,000
  characters.
- **A message belongs to a conversation** if `message_kind()` says so: it came
  after the email and references it, or, for a bounce, has no reply headers at
  all. Your own message without reply headers is another cold email that Gmail
  filed in the same thread, not a follow-up; a test caught that case.
- **A thread deleted in Gmail** comes back as a 404; the client treats it as an
  empty thread so one deletion can't make every sync fail.

### How it's tested without a real mailbox

`sync()` receives any object with the four methods of the `GmailApi` protocol.
The tests pass a `FakeGmail` that stores messages in Gmail's own JSON shape and
understands the handful of search operators sync uses, so parsing, querying and
the rules are all exercised together, with no network or credentials. The real
client was checked by building its requests offline and comparing the URLs with
the API reference.

## 10. The public demo

The demo runs on Render's free tier from `render.yaml`, a "Blueprint" that
describes the service in the repo instead of in a dashboard. That keeps the
deploy reviewable and reproducible.

- **`APP_MODE=demo` is set in the Blueprint,** and demo is also the default if
  nothing is set. The server installs only `requirements.txt`, which contains no
  Google libraries, and the demo pages read only the generated database. The one
  exception, the phone app's sign-in helper, is off unless its secrets are set in
  the dashboard, and never stores or reads mail (section 12).
- **`autoDeployTrigger: checksPass`** deploys a commit only after the GitHub
  Actions tests pass, so a broken commit never replaces a working demo.
- **`healthCheckPath: /api/health`** lets Render check that a new version is
  actually serving before switching traffic to it.
- **Free tier trade-offs:** the service sleeps after 15 minutes without visitors
  and takes about a minute to wake up, and its disk is wiped on restart. That's
  fine here: the demo database is generated at startup anyway. For a real
  product I'd use a paid instance and a managed database.
- **`.python-version`** pins Python 3.13 for Render and for tools like `uv` and
  `pyenv` on your machine.

## 11. Real data on a phone

The public demo installs on a phone directly. Real data is harder on purpose: it
lives in a SQLite file on the laptop, and the server only answers `localhost`.

**Chosen: Tailscale Serve.** Tailscale is a private network between your own
devices (free for personal use, with an iPhone app). `tailscale serve --bg 8000`
gives the laptop an HTTPS address like `https://my-laptop.tail1234.ts.net` that
only devices signed in to your account can reach, and forwards it to
`127.0.0.1:8000`. Nothing about the app changes except one setting: that name
goes in `ALLOWED_HOSTS`. The server still listens only on 127.0.0.1, the data
never leaves your devices, and HTTPS comes with it, which iOS expects for a
home-screen app.

**Rejected alternatives:**

- **Hosting the real app in the cloud.** The demo's whole promise is that no real
  email is ever on a public server. A hosted copy would also need its own login,
  a persistent disk for the database, and a way to sign in to Google again every 7
  days (the Testing-mode limit) from a server with no browser.
- **Listening on the home Wi-Fi (`0.0.0.0`).** Anyone on the same network (a dorm,
  a café) could read your inbox, and there's no HTTPS.
- **A public tunnel (ngrok, Tailscale Funnel).** It puts real data on the
  internet behind nothing but an unguessable URL.

**Keeping it current: `python -m tracker sync --every 30`.** Sync stays a command,
not part of the web server, so the server still never imports Gmail code. The
loop has two rules. Only the first run may open a sign-in page, because a later
one would wait forever for a click while you're away; after that, an expired token
prints what to run instead. And one failed run (network down, Gmail error) is
reported, not fatal. The page shows when sync last ran, so a stopped loop is
visible from the phone.

**Trade-off:** the phone sees real data only while the laptop is awake and
running both commands. An always-on machine (an old laptop, a Raspberry Pi)
would remove that limit with the same setup.

## 12. A phone app with real Gmail

Section 11 needs the laptop to be on. The goal here: real Gmail on the iPhone with
no laptop, no App Store, and no signing in every time you open it, without giving
up the rule that no real email is ever on a public server.

**Chosen: the phone does the work, the server only signs it in.**

- **The phone reads Gmail itself.** `/my/` is the same page as the demo
  (`app.js`), plus a module (`static/phone/`) that holds a JavaScript port of the
  rules (`status.py`, `companies.py`), the body parsing (`bodies.py`) and the sync
  (`sync.py`). It calls `gmail.googleapis.com` with `fetch` and keeps everything
  in IndexedDB on the phone. It answers the page's `/api/...` requests locally,
  with the same JSON shapes as the server, so `app.js` needed only a few small hooks.
- **The server keeps you signed in** (`phone_auth.py`, about 250 lines, standard
  library only). Google's OAuth for code running only in a browser gives no
  refresh token: you'd sign in again every hour. A refresh token needs a
  confidential client, which means a client secret, which can't live in
  JavaScript. So the server holds the secret and does four things:
  `/auth/start` sends you to Google, `/auth/callback` swaps the code for tokens,
  `/auth/token` turns the refresh token into a 1-hour access token, and
  `/auth/logout` revokes it.
- **The refresh token lives in a cookie, not on the server.** It's `HttpOnly`
  (JavaScript can't read it, so an XSS bug can't steal it), `Secure`,
  `SameSite=Strict` and limited to `Path=/auth`. The server has no database and
  stores nothing: each request brings its own cookie. A server restart, or
  Render's free tier wiping the disk, changes nothing.

**What the server can and can't see.** It never requests or stores a message.
But it does handle tokens: it receives the refresh token on each `/auth/token`
call and returns an access token. Someone who took over the server could misuse
tokens that pass through it. That's the honest cost of not signing in hourly. It's
limited by:

- **An allowlist of accounts.** After sign-in, the server checks the Gmail
  profile against `PHONE_ALLOWED_EMAIL` (comma-separated, for a few friends) and
  revokes the token of anyone else. A stranger who finds the URL gets nothing.
  Friends don't share anything: each cookie, and each phone's data, belongs to
  one person. `*` opens it to any Google account; that's a deliberate setting,
  never a default, and can't be mixed with a list. Opening it doesn't change what
  the server stores (nothing), but it does mean strangers trust it with their
  sign-in tokens, so `/privacy.html` says exactly what it handles.
- **Read-only, checked.** It refuses (and revokes) a sign-in whose granted scopes
  are anything other than exactly `gmail.readonly`.
- **CSRF.** Sign-in carries a random `state` value, checked against a short-lived
  cookie, so another site can't log you in to its account. `/auth/token` and
  `/auth/logout` reject requests whose `Origin` isn't this site, on top of the
  `SameSite=Strict` cookie.
- **CSP.** Pages may load scripts only from this server, and connect only to it
  and to `gmail.googleapis.com`. Email text is inserted with `textContent` and
  HTML emails become plain text, so a crafted email can't run code in the app
  that holds your token.

**Signing in again.** Google ends refresh tokens after 7 days for projects in
*Testing*. The app then shows "Sign in with Google" while keeping your saved
emails on screen. A cookie can't fix that; publishing the project (unverified,
for personal use) can, at the price of Google's "unverified app" warning.

**Two copies of the rules.** The cost of this design is that the rules exist in
Python and in JavaScript. Running Python in the browser (Pyodide) would add
megabytes to every launch. Instead, `tests/js/` mirrors the Python tests case
for case (the day 6/7/8 boundaries, daylight saving, auto-replies, bounces outside
the thread), and CI runs both.

**Rejected alternatives:**

- **Browser-only OAuth, no server.** No refresh token: a Google popup every hour,
  and iOS Home Screen apps handle popups badly.
- **Storing refresh tokens in a server database.** The server would then be a
  vault of mailbox keys, and Render's free disk doesn't persist anyway. The cookie
  keeps each token on the one device that uses it.
- **Syncing on the server and sending results to the phone.** Real mail would
  sit on a public server, which is exactly what this project promises not to do.
- **A native iOS app.** Without the App Store, a free developer account's builds
  expire after 7 days and must be reinstalled from a Mac. A web app updates
  itself on every launch.

**Unknowns, stated plainly.** The phone keeps its data in the browser's storage.
iOS gives Home Screen apps their own storage, separate from Safari, so you sign
in from inside the installed app. If iOS ever clears that storage, nothing is
lost: Gmail is the source of truth, and the next sync reads it again.

