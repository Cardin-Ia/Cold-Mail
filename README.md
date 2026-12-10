# Cold Email Tracker

[![tests](https://github.com/Cardin-Ia/Cold-Mail/actions/workflows/tests.yml/badge.svg)](https://github.com/Cardin-Ia/Cold-Mail/actions/workflows/tests.yml)

I send about ten cold internship emails a day from Gmail. This app shows them all
in one place: who I emailed, whether they replied or the email bounced, and who
I should follow up with today.

**Use it:** <https://cold-email-tracker-wl5j.onrender.com/my/>. It works in any browser: sign in with
Google and see your own emails, with nothing to install. On an iPhone you can
[add it to your Home Screen](#add-it-to-your-home-screen-iphone) like an app.
It reads Gmail with **read-only** access, and your emails are stored only on your
own device, never on the server. See [how to use it](#use-the-web-app).

**Demo with fake data:** <https://cold-email-tracker-wl5j.onrender.com> (no sign-in; the free server
takes about a minute to wake up if nobody has visited for a while).

![Dashboard with today's replies, follow-ups due, overdue follow-ups and the email table](docs/screenshots/dashboard.png)

## Features

- **Table of every cold email:** company, contact, address, subject, sent date,
  status (*no reply*, *replied*, *bounced*) and a follow-up date 7 days after sending.
- **Daily summary:** replies that arrived today, follow-ups due today, overdue
  follow-ups (oldest first), emails sent today and the reply rate. Clicking a card
  filters the table.
- **Click any email to read the conversation:** the email you sent, their reply,
  your follow-ups, auto-replies and bounce notices, with quoted text folded away.
- **Filters and search:** status tabs, a "show emails that mention" box that
  narrows everything to the topics you choose, and a search across names,
  subjects and the conversations themselves.
- **Smart status detection:** out-of-office auto-replies don't count as replies,
  your own follow-ups don't either, and bounces are caught even when Gmail files
  them outside the original thread.
- **A web app for any browser,** phone or computer: sign in with Google and go.
  On an iPhone it can be added to the Home Screen and opens like an app, with no
  App Store. It always runs the newest version and checks Gmail whenever you open it.
- **Command line:** `python -m tracker sync` pulls new data from Gmail and prints
  the daily summary in the terminal. `sync --every 30` keeps it current.

| Overdue follow-ups, one click from the summary | Search, in dark mode |
|---|---|
| ![Table filtered to overdue follow-ups](docs/screenshots/overdue-filter.png) | ![Search results in dark mode](docs/screenshots/search-dark.png) |

Clicking an email opens the conversation, on a laptop or full screen on a phone:

<p>
  <img src="docs/screenshots/conversation.png" width="68%"
       alt="The email sent to Fernhill Media, Elena's reply with the quoted text folded, and the answer to it">
  <img src="docs/screenshots/conversation-phone.png" width="27%"
       alt="The same conversation on an iPhone, full screen">
</p>

## How it works

```mermaid
flowchart LR
    subgraph laptop["Your laptop only"]
        Gmail[("Gmail API<br/>read-only")] -->|your cold email threads| Sync["python -m tracker sync"]
        Sync -->|writes| DB[("SQLite<br/>data/tracker.db")]
    end
    DB -->|reads| API["FastAPI<br/>/api/emails, /api/summary"]
    API --> UI["HTML + JavaScript<br/>table, filters, summary"]
    Demo["Demo mode:<br/>generated fake data"] -.->|instead of your data| API
```

There are two ways to run it, sharing the same page and the same rules.

**On a laptop** (above):

- **Sync** (a command, not a web page) is the only code that talks to Gmail. It
  finds the emails you sent that start a new conversation, then re-checks only the
  threads that received new mail since the last run.
- **The server** is read-only and never imports any Gmail code. In demo mode it
  serves a throwaway database of fake companies on `.example` addresses, which can
  never reach a real inbox.

**As the hosted web app** (`/my/`, below): the same rules and sync, ported to
JavaScript, run in your browser. It reads Gmail directly and stores the results in
the browser's own storage (IndexedDB) on your device. The server only signs you in:

```mermaid
flowchart LR
    subgraph phone["Your device only"]
        App["Web app in your browser<br/>sync + rules in JavaScript"] -->|saves| IDB[("IndexedDB")]
    end
    App -->|"read-only requests, 1-hour token"| Gmail[("Gmail API")]
    App -->|"cookie → 1-hour token"| Auth["Server: /auth/token<br/>sign-in only"]
    Auth -->|refresh| Google["Google sign-in"]
```

## Use the web app

### In any browser

1. Open **<https://cold-email-tracker-wl5j.onrender.com/my/>** on your phone or computer, in any browser.
2. Tap **Sign in with Google** and pick your Gmail account.
3. Google warns that it hasn't verified the app. Tap **Advanced**, then **Go to
   cold-email-tracker-wl5j.onrender.com**, and allow **read-only** access.

The first sync reads the emails you sent in the last 60 days. After that, every
time you open the app it checks Gmail for new emails and replies. Your emails are
read by your own browser, straight from Google, and saved **only on your device**.
The server just signs you in and never sees them ([privacy](tracker/static/privacy.html),
[terms](tracker/static/terms.html)).

<img src="docs/screenshots/phone-app.png" width="300"
     alt="The web app on an iPhone: sync status, replies today, follow-ups due and overdue, and the email table">

### Add it to your Home Screen (iPhone)

It then opens full screen from its own icon, like an app, with no App Store.

1. Open <https://cold-email-tracker-wl5j.onrender.com/my/> in **Safari**.
2. Tap **Share** (the square with the arrow), then **Add to Home Screen**.
3. Leave **Open as Web App** on, tap **Add**, then open it from the Home Screen
   and sign in there. A Home Screen app keeps its own storage, separate from Safari,
   so it needs its own sign-in.

On Android or a computer, Chrome and Edge offer **Install app** in the menu
instead. Every update to the code reaches the app the next time it opens.

### Choose which emails to see

- **Show emails that mention** (at the top) narrows the whole app, summary
  included, to the emails that mention **any** of the words you type, like
  `internship, research, co-op`. It looks at the subject, who you wrote to and
  what you wrote. Leave it empty to see every email you sent. It works
  instantly, with no Gmail search syntax.
- **Search** (above the table) finds emails with **all** of the words you type,
  in any order, anywhere in the conversation, their replies included. Put words
  in quotes to match a phrase.
- **Settings** sets the follow-up delay (7 days by default), signs you out, or
  deletes everything the app saved on your device. You can also remove its access
  at [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

### Good to know

- **The first open after a quiet while is slow.** Render's free server sleeps
  after 15 idle minutes. Your saved emails appear at once; the Gmail check waits
  about a minute for the server to wake up.
- **Google's limits for an unverified app:** everyone sees the warning above, and
  at most 100 people can ever sign in. Removing both takes Google's verification,
  which for Gmail access includes a paid yearly security assessment.

### Try the demo first (fake data)

<https://cold-email-tracker-wl5j.onrender.com> shows the same app filled with generated fake companies, with no sign-in.

## Hosting your own copy

The web app above runs from this repo on Render. To run your own copy (about 10
minutes, once):

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project,
   enable the **Gmail API**, and set up the **OAuth consent screen** (Google Auth
   Platform). Add your home page (`/my/`), privacy (`/privacy.html`) and terms
   (`/terms.html`) links, and your site under **Authorized domains**.
2. Under **Clients**, create an OAuth client of type **Web application**, with this
   **Authorized redirect URI** (your own site's address):

   ```
   https://cold-email-tracker-wl5j.onrender.com/auth/callback
   ```

3. In the [Render dashboard](https://dashboard.render.com), deploy this repo (see
   [Deploying](#deploying)), then add under the service's **Environment**:

   | Key | Value |
   |---|---|
   | `PUBLIC_URL` | your site's address, like `https://cold-email-tracker-wl5j.onrender.com` |
   | `PHONE_CLIENT_ID` | the client ID |
   | `PHONE_CLIENT_SECRET` | the client secret |
   | `PHONE_ALLOWED_EMAIL` | who may sign in: your Gmail address, several separated by commas, or `*` for anyone |

4. Who can sign in also depends on Google: while the project is in **Testing**,
   only the **test users** you list can, and they must sign in again every 7 days.
   To let anyone in, set `PHONE_ALLOWED_EMAIL` to `*` and click **Audience →
   Publish app**.

Why this design, and what the server can and can't see:
[design notes, section 12](docs/DESIGN.md#12-a-phone-app-with-real-gmail).

## Quick start (demo data, no Google account needed)

Requires Python 3.11 or newer.

```bash
git clone https://github.com/Cardin-Ia/Cold-Mail.git
cd Cold-Mail
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m tracker serve
```

Open <http://localhost:8000>. Interactive API docs are at <http://localhost:8000/docs>.

## Running it on your laptop instead

### 1. Create a Google OAuth client (once, about 5 minutes)

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project
   (for example `cold-email-tracker`).
2. Go to **APIs & Services → Library**, search for **Gmail API** and click **Enable**.
3. Go to **Google Auth platform → Branding**. If it says *not configured yet*, click
   **Get started**: enter an app name and your email, choose **External** as the
   audience, add your contact email, accept the policy and click **Create**.
4. Go to **Google Auth platform → Audience → Test users → Add users** and add
   your own Gmail address.
5. Go to **Google Auth platform → Clients → Create client**, choose
   **Application type: Desktop app**, name it and click **Create**. Keep the
   window with the **Client ID** and **Client secret** open.

### 2. Configure

```bash
pip install -r requirements-gmail.txt
cp .env.example .env
```

Edit `.env`:

```ini
APP_MODE=gmail
GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-client-secret
# Optional: only track emails whose subject mentions "internship"
GMAIL_QUERY=in:sent subject:internship
```

`.env` is gitignored. Every setting is explained in [`.env.example`](.env.example).

### 3. Sign in, sync and open the app

```bash
python -m tracker auth      # a browser window asks for read-only Gmail access
python -m tracker sync      # imports the last 60 days, then prints today's summary
python -m tracker serve     # http://localhost:8000
```

Run `python -m tracker sync` whenever you want fresh data. Each run only looks at
mail since the previous one. To keep it current while your laptop is on, use
`python -m tracker sync --every 30` (every 30 minutes, until Ctrl+C).

> **Why you may have to sign in again every week:** Google limits apps in
> "Testing" status to 7-day authorizations. Publishing an app that uses a Gmail
> read scope means going through Google's verification for restricted scopes,
> which isn't worth it for a personal tool. When the token expires, `sync` opens
> the browser so you can sign in again (`sync --every` prints a reminder instead).

## The laptop version on your phone, with Tailscale

If you run the laptop version (above) instead of the web app, your phone can show it too.

Real data stays on your laptop, and the server only answers `localhost`.
[Tailscale](https://tailscale.com) (free for personal use) is a private network
between your own devices, so the phone can reach the laptop without anything
being exposed to the internet.

1. Install Tailscale on your laptop, and from the App Store on your iPhone. Sign
   in to both with the same account.
2. On the laptop, share the app with your own devices:

   ```bash
   tailscale serve --bg 8000
   ```

   The first time, it asks you to turn on HTTPS certificates for your network.
   It prints your laptop's private address, like `https://my-laptop.tail1234.ts.net`.
3. Add that name, without `https://`, to `.env`:

   ```ini
   ALLOWED_HOSTS=my-laptop.tail1234.ts.net
   ```

4. Start the app and keep it synced, in two terminals:

   ```bash
   python -m tracker serve
   ```

   ```bash
   python -m tracker sync --every 30
   ```

5. On the iPhone, open `https://my-laptop.tail1234.ts.net` in Safari and add it to
   the Home Screen as above.

Only devices signed in to your Tailscale account can open it, and the server
still listens only on 127.0.0.1. It works while the laptop is awake and both
commands are running; the header shows when Gmail was last synced. To stop
sharing, run `tailscale serve reset`. Why not just put the real app online? See
[design notes, section 11](docs/DESIGN.md#11-real-data-on-a-phone).

## How statuses are decided

| Status | Rule |
|---|---|
| **Replied** | Someone else wrote in the thread: not an auto-reply, not your own follow-up or draft, and not an answer to a different email that Gmail grouped into the same thread (checked with the `In-Reply-To`/`References` headers) |
| **Bounced** | A delivery-failure notice from `mailer-daemon`/`postmaster`, in the thread or matched by the failed address |
| **No reply** | Anything else. Out-of-office replies (`Auto-Submitted` header, RFC 3834) don't count |

A reply beats a bounce, and statuses only move forward: deleting a reply in
Gmail doesn't make it "no reply" again. The follow-up date is the day you sent the
email **in your timezone** plus 7 days. It's *due* on day 7 and *overdue* from
day 8. Replied and bounced emails need no follow-up.

## Running the tests

```bash
pip install -r requirements-dev.txt
pytest                              # 211 tests, about two seconds
node --test tests/js/*.test.mjs     # 24 tests for the web app's JavaScript
ruff check . && ruff format --check .
```

The tests cover every status rule and its edge cases (auto-replies, drafts,
same-subject threads, bounces outside the thread), the day 6/7/8 boundaries,
timezones and daylight saving, the database constraints, the API, turning MIME
and HTML email bodies into text, the Gmail sync against a fake mailbox, and the
web app's sign-in against a fake Google. The web app's JavaScript copy of the
rules and the sync has its own tests, mirroring the Python ones. No network or
Google account is needed. GitHub Actions runs them on Python 3.11 and 3.13 and on
Node for every push.

## Deploying

The repo includes a [Render](https://render.com) Blueprint ([`render.yaml`](render.yaml))
that deploys the demo and the web app on Render's free tier:

1. Sign in to Render with GitHub.
2. Click **New → Blueprint**, pick this repository and click **Apply**.
3. Once Render shows the new site's address, add it as `PUBLIC_URL` under the
   service's **Environment**.

Moving to a new address? Set `REDIRECT_TO` on the old service to the new address,
and every old link and Home Screen icon is sent to the same page there.

The service runs with `APP_MODE=demo` and installs only `requirements.txt` (no
Google libraries). Its only secrets are the web app's sign-in settings, which you
add in Render's dashboard ([Hosting your own copy](#hosting-your-own-copy)); without
them, sign-in is switched off and only the demo works. Each commit deploys after the tests pass.
Free instances sleep after 15 idle minutes, so the first visit after a while
takes about a minute.

## Design decisions

The full reasoning, with the trade-offs, is in [docs/DESIGN.md](docs/DESIGN.md). In short:

- **The public server never sees an email.** On the laptop, only the sync command
  reads Gmail. In the web app, your browser reads Gmail itself and stores the
  results on your device; the server only handles sign-in.
  That's what makes it safe to deploy the same code publicly.
- **Least privilege:** the `gmail.readonly` scope. Message text is downloaded only
  for threads that one of your cold emails started, and stays in a local file.
- **The rules are pure functions** (`tracker/status.py`): no database, network or
  clock, with "today" passed in. That makes the riskiest logic the easiest to test.
- **FastAPI + SQLite + plain SQL:** typed validation and `/docs` for free, a
  one-file database, and about ten queries that are all visible in `db.py`.
  An ORM would be more abstraction than this needs.
- **An installable web app, not a native one:** a manifest and an icon make it a
  home-screen app on an iPhone, with no App Store review and one codebase. There's
  no service worker, so every launch runs the newest version.
- **Plain HTML and JavaScript, no framework:** one page doesn't justify a build
  step. All text is inserted with `textContent`, so names and subjects can't
  inject scripts.
- **Time zones done deliberately:** UTC in the database, your timezone for "which
  day", and calendar-day arithmetic so daylight saving can't shift a follow-up.
- **Secure defaults:** demo mode unless configured otherwise, secrets only in
  `.env`, a token file readable only by you, and real data served only to
  `localhost` (or a private Tailscale name you list).

## Project structure

```
tracker/
  status.py      pure rules: status, follow-up dates, daily summary
  sync.py        Gmail → rules → database (talks to Gmail through a small interface)
  bodies.py      email text: MIME parts and HTML to plain text, quoted replies
  gmail.py       OAuth and the read-only Gmail client (the only Google import)
  db.py          every SQL query; schema.sql has the tables
  main.py        FastAPI app: JSON API + static front end
  phone_auth.py  sign-in helper for the web app: Google OAuth, who may sign in
  demo.py        fake sample data generated relative to today
  companies.py   jane@jobs.acme.com → "Acme"
  config.py      typed settings from .env
  static/        index.html, app.js, styles.css, the web app manifest and icons
    my/          the web app's page and manifest (same app.js); privacy and terms pages
    phone/       the web app: Gmail client, sync and rules in JavaScript, IndexedDB
tests/           one test file per module, plus a fake Gmail; js/ for the web app
docs/            DESIGN.md and screenshots
```

## Limitations and ideas

- Company names are guessed from the email domain (`jpmchase.com` becomes "Jpmchase").
  Manual edits would need a write API, which the read-only demo deliberately lacks.
- One row per email, using the first `To` recipient.
- Sending a follow-up doesn't reset the follow-up date yet, so the email stays
  overdue until they answer. The conversation view does show your follow-ups.
- HTML emails are shown as plain text, without images or formatting. That's
  deliberate: it's simpler and safer than rendering someone else's HTML.
- Next steps I'd consider: a local-only "Sync now" button, a weekly reply-rate chart,
  and notes per contact.

## License

[MIT](LICENSE)
