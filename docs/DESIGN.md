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
