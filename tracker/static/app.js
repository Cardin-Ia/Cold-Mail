// Cold Email Tracker front end. Plain JavaScript, no build step.
//
// Every piece of text from the API is put on the page with textContent, never
// innerHTML. Names and subjects come from email headers, so treating them as
// HTML would let a crafted name run a script (XSS).

"use strict";

const STATUS_LABELS = { no_reply: "No reply", replied: "Replied", bounced: "Bounced" };
const KIND_LABELS = {
  sent: "Sent",
  follow_up: "Follow-up",
  reply: "Reply",
  auto_reply: "Auto-reply",
  bounce: "Bounce notice",
};
const FOLLOW_UP_LABELS = { due: "Follow-ups due today", overdue: "Overdue follow-ups" };
const SEARCH_DELAY_MS = 250;
const CARD_LIST_LIMIT = 3;
// Installed on a phone, the app can stay open in the background for days. Reload
// the data when it comes back to the screen, and every few minutes while it's open.
const STALE_AFTER_MS = 60_000;
const REFRESH_EVERY_MS = 5 * 60_000;

// Filters live in the URL (?status=replied&q=acme), so a filtered view can be
// bookmarked and survives a reload.
const params = new URLSearchParams(location.search);
const state = {
  status: params.get("status") || "",
  followUp: params.get("follow_up") || "",
  q: params.get("q") || "",
  email: params.get("email") || "", // the email open in the detail view
};

let today = null; // "YYYY-MM-DD" in the server's timezone, from /api/summary
let inFlight = null; // AbortController for the latest /api/emails request
let detailRequest = null; // AbortController for the latest /api/emails/{id} request
let loadedAt = 0; // when the data on screen was fetched (ms)
let mode = null; // "demo", "gmail" or "phone", from /api/summary
let lastSyncedAt = null; // when Gmail was last read, from /api/summary

// The phone app (/my/, see phone/main.js) keeps the data on the phone: it answers the
// same /api/... requests locally, and reads Gmail itself when the page refreshes.
const phoneApp = window.phoneApp || null;

const $ = (id) => document.getElementById(id);

// --- Small helpers ------------------------------------------------------------

/** Create an element with text content and optional class. Never parses HTML. */
function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

/**
 * Parse "2026-12-08" as a calendar date. `new Date("2026-12-08")` would mean
 * midnight UTC, which is still Dec 7 in California: the classic off-by-one.
 */
function parseDay(isoDay) {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day));
}

function daysBetween(fromIsoDay, toIsoDay) {
  return Math.round((parseDay(toIsoDay) - parseDay(fromIsoDay)) / 86_400_000);
}

const shortDate = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
const longDate = new Intl.DateTimeFormat(undefined, {
  weekday: "long", month: "long", day: "numeric", year: "numeric", timeZone: "UTC",
});

// Message times are shown in the app's timezone (set from /api/summary), like every
// other date on the page, not in whatever timezone the browser happens to be in.
let messageTime = timeFormat(undefined);

function timeFormat(timeZone) {
  const options = { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
  try {
    return new Intl.DateTimeFormat(undefined, { ...options, timeZone });
  } catch {
    return new Intl.DateTimeFormat(undefined, options); // a timezone this browser doesn't know
  }
}

function formatDay(isoDay) {
  return shortDate.format(parseDay(isoDay));
}

/** "Jane Doe <jane@acme.com>" -> "Jane Doe"; a bare address stays as it is. */
function displayName(header) {
  const match = header.match(/^\s*"?([^"<]*?)"?\s*<([^>]*)>\s*$/);
  if (!match) return header.trim();
  return match[1].trim() || match[2].trim();
}

const relativeTime = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

function ago(isoTime) {
  const minutes = Math.round((Date.now() - new Date(isoTime)) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return relativeTime.format(-minutes, "minute");
  const hours = Math.round(minutes / 60);
  if (hours < 24) return relativeTime.format(-hours, "hour");
  return relativeTime.format(-Math.round(hours / 24), "day");
}

function writeUrl() {
  const query = new URLSearchParams();
  if (state.status) query.set("status", state.status);
  if (state.followUp) query.set("follow_up", state.followUp);
  if (state.q.trim()) query.set("q", state.q.trim());
  if (state.email) query.set("email", state.email);
  const search = query.toString();
  history.replaceState(null, "", search ? `?${search}` : location.pathname);
}

async function getJSON(url, signal) {
  if (phoneApp) {
    await phoneApp.ready;
    return phoneApp.api.get(url);
  }
  const response = await fetch(url, { signal, headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return response.json();
}

// --- Summary --------------------------------------------------------------------

function fillCardList(listId, emails, describe) {
  const list = $(listId);
  list.replaceChildren(
    ...emails.slice(0, CARD_LIST_LIMIT).map((e) => el("span", describe(e), "card-item")),
  );
  if (emails.length > CARD_LIST_LIMIT) {
    list.append(el("span", `+ ${emails.length - CARD_LIST_LIMIT} more`, "card-item muted"));
  }
}

const who = (e) => `${e.contact_name || e.contact_email} · ${e.company}`;

async function loadSummary() {
  const s = await getJSON("/api/summary");
  today = s.today;
  messageTime = timeFormat(s.timezone);
  mode = s.mode;
  lastSyncedAt = s.last_synced_at;
  renderSyncStatus();

  $("today-line").textContent =
    `${longDate.format(parseDay(s.today))} · ${s.timezone.replaceAll("_", " ")} · ` +
    `follow up after ${s.follow_up_days} days`;
  $("demo-badge").hidden = s.mode !== "demo";

  $("count-replies").textContent = s.replies_today.length;
  fillCardList("list-replies", s.replies_today, who);

  $("count-due").textContent = s.due_today.length;
  fillCardList("list-due", s.due_today, who);

  $("count-overdue").textContent = s.overdue.length;
  fillCardList("list-overdue", s.overdue, (e) => {
    const late = daysBetween(e.follow_up_on, s.today);
    return `${who(e)} (${late}d)`;
  });

  const delivered = s.total - s.bounced;
  $("reply-rate").textContent = s.reply_rate === null ? "–" : `${Math.round(s.reply_rate * 100)}%`;
  $("stats-list").replaceChildren(
    el("span", `${s.replied} replies from ${delivered} delivered`, "card-item"),
    el("span", `${s.bounced} bounced · ${s.sent_today} sent today`, "card-item"),
  );
}

/** With real data, say how fresh it is. */
function renderSyncStatus() {
  let text = "";
  if (mode === "gmail" || mode === "phone") {
    text = lastSyncedAt ? `Gmail synced ${ago(lastSyncedAt)} ·` : "Not synced with Gmail yet ·";
  }
  $("sync-status").textContent = text;
}

/** Reload what's on screen. `force`: the phone app reads Gmail even if it just did. */
async function refresh({ force = false } = {}) {
  const button = $("refresh");
  button.disabled = true;
  button.textContent = "Refreshing…";
  try {
    if (phoneApp) {
      await loadSummary().catch(() => {}); // show what's saved right away…
      await phoneApp.sync({ force }); // …then check Gmail
    }
    await loadSummary(); // sets `today`, which the table's follow-up column needs
    await loadEmails();
    loadedAt = Date.now();
  } finally {
    button.disabled = false;
    button.textContent = "Refresh";
  }
}

// --- Table ----------------------------------------------------------------------

function statusBadge(status) {
  return el("span", STATUS_LABELS[status] || status, `badge badge-${status}`);
}

/** "3d overdue" / "today" / "in 4d", with a class for its color. */
function followUpNote(email) {
  const days = daysBetween(today, email.follow_up_on);
  if (email.follow_up === "overdue") return el("span", `${-days}d overdue`, "follow-note overdue");
  if (email.follow_up === "due") return el("span", "today", "follow-note due");
  return el("span", `in ${days}d`, "follow-note muted");
}

function followUpCell(email) {
  const cell = el("td");
  if (email.follow_up === "not_needed") {
    cell.append(el("span", "—", "muted"));
    cell.setAttribute("aria-label", "No follow-up needed");
    return cell;
  }
  cell.append(el("span", formatDay(email.follow_up_on), "follow-date"), followUpNote(email));
  return cell;
}

function emailRow(email) {
  const row = el("tr");
  row.className = `row-${email.follow_up}`;
  // The whole row opens the email; the button makes that reachable by keyboard
  // and screen readers. Its click bubbles up to the row's handler.
  row.addEventListener("click", () => {
    if (!getSelection().toString()) openEmail(email.id, email); // not while selecting text
  });
  const open = el("button", email.company, "row-link");
  open.type = "button";
  const company = el("td", "", "company");
  company.append(open);

  const contact = el("td");
  contact.append(
    el("span", email.contact_name || "", "contact-name"),
    el("span", email.contact_email, "contact-email"),
  );

  const subject = el("td", email.subject, "col-subject subject");
  subject.title = email.subject;

  const sent = el("td", formatDay(email.sent_on));
  sent.title = new Date(email.sent_at).toLocaleString();

  const status = el("td");
  status.append(statusBadge(email.status));

  row.append(company, contact, subject, sent, status, followUpCell(email));
  return row;
}

async function loadEmails() {
  const query = new URLSearchParams();
  if (state.status) query.set("status", state.status);
  if (state.followUp) query.set("follow_up", state.followUp);
  if (state.q.trim()) query.set("q", state.q.trim());
  writeUrl();

  // Cancel the previous request: if "acm" answers after "acme", the older
  // results must not overwrite the newer ones.
  inFlight?.abort();
  inFlight = new AbortController();

  let body;
  try {
    body = await getJSON(`/api/emails?${query}`, inFlight.signal);
  } catch (error) {
    if (error.name === "AbortError") return;
    throw error;
  }

  $("rows").replaceChildren(...body.emails.map(emailRow));
  $("result-count").textContent = `${body.count} ${body.count === 1 ? "email" : "emails"}`;

  const empty = $("empty");
  empty.hidden = body.count > 0;
  if (body.count === 0) {
    const filtered = state.status || state.followUp || state.q.trim();
    empty.textContent = filtered
      ? "No emails match these filters."
      : phoneApp
        ? "No emails yet. Once you sign in, the cold emails you sent recently show up here."
        : "No emails yet. Run `python -m tracker sync` to import them from Gmail.";
  }
}

// --- Detail view: the conversation of one email -------------------------------

function messageCard(message, repliedBefore) {
  const mine = message.kind === "sent" || message.kind === "follow_up";
  const label =
    message.kind === "follow_up" && repliedBefore ? "Your reply" : KIND_LABELS[message.kind];

  const from = el("span", mine ? "You" : displayName(message.sender), "message-from");
  from.title = message.sender;
  const time = el("time", messageTime.format(new Date(message.sent_at)), "message-time");
  time.dateTime = message.sent_at;
  const head = el("header", "", "message-head");
  head.append(from, el("span", label || message.kind, `kind kind-${message.kind}`), time);

  const card = el("article", "", `message message-${message.kind}`);
  card.append(head);
  if (mine && message.recipients) card.append(el("p", `To ${message.recipients}`, "message-to"));
  // Plain text in a pre-wrap block: line breaks show, and nothing is parsed as HTML.
  const body = message.body || "(No text)";
  card.append(el("div", body, message.body ? "message-body" : "message-body muted"));
  if (message.quoted) {
    const quoted = el("details", "", "message-quoted");
    quoted.append(el("summary", "Show quoted text"), el("div", message.quoted, "message-body"));
    card.append(quoted);
  }
  return card;
}

function renderDetailHeader(email) {
  $("detail-company").textContent = email.company;
  $("detail-subject").textContent = email.subject || "(no subject)";
  const contact = email.contact_name
    ? `${email.contact_name} · ${email.contact_email}`
    : email.contact_email;
  const meta = [el("span", contact), statusBadge(email.status)];
  if (email.follow_up !== "not_needed" && today) {
    const followUp = el("span", `Follow up ${formatDay(email.follow_up_on)} · `);
    followUp.append(followUpNote(email));
    meta.push(followUp);
  }
  $("detail-meta").replaceChildren(...meta);
}

function renderMessages(messages) {
  if (messages.length === 0) {
    const note = "This conversation hasn't been downloaded yet. " +
      "Run `python -m tracker sync`, then open it again.";
    $("detail-messages").replaceChildren(el("p", note, "muted thread-note"));
    return;
  }
  let replied = false;
  const cards = messages.map((message) => {
    const card = messageCard(message, replied);
    replied ||= message.kind === "reply";
    return card;
  });
  $("detail-messages").replaceChildren(...cards);
}

/** Open the detail view. `preview` is the row's data, shown while the rest loads. */
async function openEmail(id, preview = null) {
  state.email = String(id);
  writeUrl();
  if (preview) renderDetailHeader(preview);
  else $("detail-subject").textContent = "Loading…";
  $("detail-messages").replaceChildren(el("p", "Loading the conversation…", "muted thread-note"));
  const dialog = $("detail");
  if (!dialog.open) dialog.showModal();

  detailRequest?.abort();
  detailRequest = new AbortController();
  try {
    const email = await getJSON(`/api/emails/${encodeURIComponent(id)}`, detailRequest.signal);
    renderDetailHeader(email);
    renderMessages(email.messages);
    $("detail-messages").scrollTop = 0;
  } catch (error) {
    if (error.name === "AbortError") return;
    $("detail-messages").replaceChildren(
      el("p", `Couldn't load this email (${error.message}).`, "muted thread-note"),
    );
  }
}

function wireUpDetail() {
  const dialog = $("detail");
  $("detail-close").addEventListener("click", () => dialog.close());
  // A click on the dimmed backdrop lands on the <dialog> itself: close.
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    detailRequest?.abort();
    state.email = "";
    writeUrl();
  });
}

// --- Filters --------------------------------------------------------------------

function renderFilters() {
  for (const tab of document.querySelectorAll("[data-status]")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.status === state.status && !state.followUp));
  }
  for (const card of document.querySelectorAll("[data-filter-follow-up]")) {
    card.setAttribute("aria-pressed", String(card.dataset.filterFollowUp === state.followUp));
  }
  for (const card of document.querySelectorAll("[data-filter-status]")) {
    card.setAttribute(
      "aria-pressed",
      String(!state.followUp && card.dataset.filterStatus === state.status),
    );
  }
  $("clear-follow-up").hidden = !state.followUp;
  $("follow-up-chip-text").textContent = FOLLOW_UP_LABELS[state.followUp] || "";
  $("search").value = state.q;
}

function update(changes) {
  Object.assign(state, changes);
  renderFilters();
  loadEmails().catch(showError);
}

function showError(error) {
  console.error(error);
  const hint = phoneApp ? "" : " Is the server running?";
  $("result-count").textContent = `Couldn't load data (${error.message}).${hint}`;
}

function wireUp() {
  for (const tab of document.querySelectorAll("[data-status]")) {
    tab.addEventListener("click", () => update({ status: tab.dataset.status, followUp: "" }));
  }
  for (const card of document.querySelectorAll("[data-filter-follow-up]")) {
    card.addEventListener("click", () => {
      const value = card.dataset.filterFollowUp;
      update({ followUp: state.followUp === value ? "" : value, status: "" });
    });
  }
  for (const card of document.querySelectorAll("[data-filter-status]")) {
    card.addEventListener("click", () => update({ status: card.dataset.filterStatus, followUp: "" }));
  }
  $("clear-follow-up").addEventListener("click", () => update({ followUp: "" }));
  $("refresh").addEventListener("click", () => refresh({ force: true }).catch(showError));
  window.refreshPage = (options) => refresh(options).catch(showError);
  // Redraw from the data already loaded (the phone app's filters), without syncing.
  window.reloadPage = () => loadSummary().then(loadEmails).catch(showError);

  // Fresh data whenever the app comes back to the screen (switching apps, unlocking
  // the phone), and every few minutes while it's visible.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - loadedAt > STALE_AFTER_MS) {
      refresh().catch(showError);
    }
  });
  setInterval(() => {
    if (document.visibilityState === "visible") refresh().catch(showError);
  }, REFRESH_EVERY_MS);
  setInterval(renderSyncStatus, STALE_AFTER_MS); // keep "synced 5 minutes ago" current

  // Debounce: wait until typing pauses instead of sending a request per keystroke.
  let timer;
  $("search").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => update({ q: event.target.value }), SEARCH_DELAY_MS);
  });
}

async function main() {
  wireUp();
  wireUpDetail();
  renderFilters();
  try {
    await refresh();
    if (state.email) openEmail(state.email); // a link to one email, e.g. ?email=12
  } catch (error) {
    showError(error);
  }
}

main();
