// The web app (/my/): your real Gmail, read by your browser and stored only on your
// device. (The folder is called phone/ because it started as an iPhone app.)
//
//   browser ──(cookie)──> /auth/token on the server ──> Google: a 1-hour access token
//   browser ──(token)───> gmail.googleapis.com: read-only, straight from the browser
//   browser ──────────── IndexedDB: emails and conversations, never sent anywhere
//
// The server's only job is sign-in (tracker/phone_auth.py): it holds the OAuth client
// secret and keeps the long-lived refresh token in an HttpOnly cookie, so you don't
// sign in every hour. Your mail never passes through it.
//
// app.js draws the page as it does for the server version; it calls
// window.phoneApp.api instead of fetch("/api/..."), and phoneApp.sync() on refresh.

import { DEFAULT_FOLLOW_UP_DAYS } from "./rules.js";
import { Dataset, load, localApi, remove, save, topicTerms } from "./store.js";
import { HEADERS, sync } from "./sync.js";

const GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me";
const MIN_SYNC_GAP_MS = 2 * 60_000; // opening the app twice in a minute doesn't sync twice
// Every email you sent that starts a conversation is imported; the "Show emails
// that mention" box then filters on this device, instantly, without re-reading Gmail.
const GMAIL_QUERY = "in:sent";
const DEFAULT_SETTINGS = { topics: "", followUpDays: DEFAULT_FOLLOW_UP_DAYS, lookbackDays: 60 };
const TOPIC_DELAY_MS = 300;
const AUTH_MESSAGES = {
  ok: "Signed in. Reading your sent mail…",
  cancelled: "Sign-in cancelled.",
  wrong_account: "That Google account isn't allowed to use this app. Ask whoever set it up to add it.",
  expired: "Sign-in took too long or was opened twice. Try again.",
  failed: "Sign-in didn't work. Try again.",
};

const $ = (id) => document.getElementById(id);
const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

class SignedOut extends Error {}
class NotSetUp extends Error {}

// --- Access tokens, from the sign-in helper ---------------------------------------------

let token = null; // { value, expiresAt }, in memory only

async function accessToken() {
  if (token && Date.now() < token.expiresAt) return token.value;
  const response = await fetch("/auth/token", { method: "POST", credentials: "same-origin" });
  if (response.status === 401) throw new SignedOut();
  if (response.status === 404) throw new NotSetUp();
  if (!response.ok) throw new Error(`the sign-in helper answered ${response.status}`);
  const body = await response.json();
  token = { value: body.access_token, expiresAt: Date.now() + (body.expires_in - 60) * 1000 };
  return token.value;
}

// --- Gmail, straight from the phone -----------------------------------------------------

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** GET a Gmail API path. null for 404 (e.g. a thread deleted since it was listed). */
async function gmail(path, params = {}) {
  const url = new URL(GMAIL + path);
  for (const [name, value] of Object.entries(params)) {
    for (const v of [].concat(value)) url.searchParams.append(name, v);
  }
  for (let attempt = 0; ; attempt++) {
    const response = await fetch(url, { headers: { Authorization: `Bearer ${await accessToken()}` } });
    if (response.ok) return response.json();
    if (response.status === 404) return null;
    if (response.status === 401 && attempt === 0) {
      token = null; // expired early or revoked: get a new one, once
      continue;
    }
    // 429 and 403 rateLimitExceeded: too many requests. 5xx: Google's side. Back off.
    const retryable = response.status === 429 || response.status === 403 || response.status >= 500;
    if (retryable && attempt < 4) {
      await sleep(2 ** attempt * 1000 + Math.random() * 500);
      continue;
    }
    throw new Error(`Gmail answered ${response.status}`);
  }
}

const gmailApi = {
  async myAddress() {
    return (await gmail("/profile")).emailAddress;
  },
  async listMessages(q) {
    const refs = [];
    let pageToken;
    do {
      const page = await gmail("/messages", { q, maxResults: 500, ...(pageToken ? { pageToken } : {}) });
      refs.push(...(page?.messages || []));
      pageToken = page?.nextPageToken;
    } while (pageToken);
    return refs;
  },
  async getMessage(id) {
    return gmail(`/messages/${encodeURIComponent(id)}`, { format: "metadata", metadataHeaders: HEADERS });
  },
  async getThread(id) {
    return (await gmail(`/threads/${encodeURIComponent(id)}`, { format: "full" })) || { id, messages: [] };
  },
};

// --- State --------------------------------------------------------------------------

const dataset = new Dataset(); // one object, reset in place, so `api` always sees it
let settings = { ...DEFAULT_SETTINGS };
let running = null; // the sync in progress, if any

const ready = (async () => {
  try {
    Object.assign(dataset, new Dataset((await load("dataset")) || {}));
    const saved = (await load("settings")) || {};
    if ("query" in saved) {
      // Older versions imported only what a Gmail search matched: read everything again.
      if (saved.query !== GMAIL_QUERY) dataset.lastSync = null;
      delete saved.query;
    }
    settings = { ...DEFAULT_SETTINGS, ...saved };
  } catch (error) {
    // e.g. storage turned off: still usable, nothing is kept between visits
    console.error(error);
    showStatus("This browser won't let the app save data, so it will re-read Gmail each time.");
  }
})();

const api = localApi(dataset, () => ({
  timeZone,
  followUpDays: settings.followUpDays,
  now: Date.now(),
  topics: topicTerms(settings.topics),
}));

// --- The phone bar: sign-in, sync progress, settings --------------------------------

function showStatus(text) {
  $("phone-status").textContent = text;
}

function showSignedIn(signedIn) {
  $("sign-in").hidden = signedIn;
  $("sign-out").hidden = !signedIn;
}

function describe(report) {
  const parts = [];
  if (report.newEmails.length) {
    parts.push(`${report.newEmails.length} new ${report.newEmails.length === 1 ? "email" : "emails"}`);
  }
  const replies = report.statusChanges.filter(([, status]) => status === "replied").length;
  if (replies) parts.push(`${replies} new ${replies === 1 ? "reply" : "replies"}`);
  return parts.length ? `Up to date: ${parts.join(", ")}.` : "";
}

/**
 * Bring this device's copy up to date with Gmail. Skipped if it ran a moment ago,
 * unless `force` (the Refresh button). Never throws: problems show in the status bar,
 * and the emails already saved stay on screen.
 */
async function syncWithGmail({ force = false } = {}) {
  await ready;
  if (running) return running;
  if (!force && dataset.lastSync && Date.now() - dataset.lastSync < MIN_SYNC_GAP_MS) return;
  running = (async () => {
    try {
      const report = await sync(gmailApi, dataset, {
        query: GMAIL_QUERY,
        lookbackDays: settings.lookbackDays,
        now: Date.now(),
        onProgress: showStatus,
      });
      showSignedIn(true);
      showStatus(describe(report));
      await save("dataset", dataset.toJSON()).catch(console.error);
    } catch (error) {
      if (error instanceof SignedOut) {
        showSignedIn(false);
        showStatus(dataset.emails.length
          ? "Signed out of Gmail. Sign in to check for new replies."
          : "Sign in with Google to read your sent emails.");
      } else if (error instanceof NotSetUp) {
        $("sign-in").hidden = true; // it can't work yet
        showStatus("Gmail sign-in isn't set up on this server yet. See \"Hosting your own copy\" in the README.");
      } else {
        console.error(error);
        showStatus(`Couldn't reach Gmail (${error.message}). Showing what's saved in this browser.`);
      }
    } finally {
      running = null;
    }
  })();
  return running;
}

async function signOut() {
  await fetch("/auth/logout", { method: "POST", credentials: "same-origin" }).catch(console.error);
  token = null;
  showSignedIn(false);
  showStatus("Signed out. Your emails stay in this browser until you delete them.");
}

async function deleteLocalData() {
  if (!confirm("Delete every email this app saved in this browser? Gmail isn't changed.")) return;
  await Promise.all([remove("dataset"), remove("settings")]).catch(console.error);
  Object.assign(dataset, new Dataset());
  settings = { ...DEFAULT_SETTINGS };
  fillSettingsForm();
  showStatus("Deleted. Refresh to read Gmail again.");
  window.refreshPage?.();
}

function fillSettingsForm() {
  $("topics").value = settings.topics;
  $("setting-days").value = settings.followUpDays;
}

async function saveSettings(event) {
  event.preventDefault();
  const followUpDays = Number($("setting-days").value) || DEFAULT_SETTINGS.followUpDays;
  settings = { ...settings, followUpDays };
  await save("settings", settings).catch(console.error);
  $("settings").open = false;
  window.refreshPage?.();
}

/** The "Show emails that mention" box: saved, and applied as you type. */
function wireUpTopics() {
  let timer;
  $("topics").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      settings = { ...settings, topics: event.target.value };
      await save("settings", settings).catch(console.error);
      window.reloadPage?.();
    }, TOPIC_DELAY_MS);
  });
}

function wireUpPhoneBar() {
  // The result of a sign-in, passed back by /auth/callback as ?auth=...
  const params = new URLSearchParams(location.search);
  const outcome = params.get("auth");
  if (outcome) {
    showStatus(AUTH_MESSAGES[outcome] || "");
    params.delete("auth");
    const rest = params.toString();
    history.replaceState(null, "", rest ? `?${rest}` : location.pathname);
  }
  $("sign-out").addEventListener("click", () => signOut());
  $("delete-data").addEventListener("click", () => deleteLocalData());
  $("settings-form").addEventListener("submit", (event) => saveSettings(event));
  wireUpTopics();
  ready.then(fillSettingsForm);
}

wireUpPhoneBar();

window.phoneApp = { ready, api, sync: syncWithGmail };
