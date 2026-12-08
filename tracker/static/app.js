// Cold Email Tracker front end. Plain JavaScript, no build step.
//
// Every piece of text from the API is put on the page with textContent, never
// innerHTML. Names and subjects come from email headers, so treating them as
// HTML would let a crafted name run a script (XSS).

"use strict";

const STATUS_LABELS = { no_reply: "No reply", replied: "Replied", bounced: "Bounced" };
const FOLLOW_UP_LABELS = { due: "Follow-ups due today", overdue: "Overdue follow-ups" };
const SEARCH_DELAY_MS = 250;
const CARD_LIST_LIMIT = 3;

// Filters live in the URL (?status=replied&q=acme), so a filtered view can be
// bookmarked and survives a reload.
const params = new URLSearchParams(location.search);
const state = {
  status: params.get("status") || "",
  followUp: params.get("follow_up") || "",
  q: params.get("q") || "",
};

let today = null; // "YYYY-MM-DD" in the server's timezone, from /api/summary
let inFlight = null; // AbortController for the latest /api/emails request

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

function formatDay(isoDay) {
  return shortDate.format(parseDay(isoDay));
}

async function getJSON(url, signal) {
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

// --- Table ----------------------------------------------------------------------

function statusBadge(status) {
  return el("span", STATUS_LABELS[status] || status, `badge badge-${status}`);
}

function followUpCell(email) {
  const cell = el("td");
  if (email.follow_up === "not_needed") {
    cell.append(el("span", "—", "muted"));
    cell.setAttribute("aria-label", "No follow-up needed");
    return cell;
  }
  const date = el("span", formatDay(email.follow_up_on), "follow-date");
  const days = daysBetween(today, email.follow_up_on);
  let note;
  if (email.follow_up === "overdue") note = el("span", `${-days}d overdue`, "follow-note overdue");
  else if (email.follow_up === "due") note = el("span", "today", "follow-note due");
  else note = el("span", `in ${days}d`, "follow-note muted");
  cell.append(date, note);
  return cell;
}

function emailRow(email) {
  const row = el("tr");
  row.className = `row-${email.follow_up}`;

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

  row.append(el("td", email.company, "company"), contact, subject, sent, status, followUpCell(email));
  return row;
}

async function loadEmails() {
  const query = new URLSearchParams();
  if (state.status) query.set("status", state.status);
  if (state.followUp) query.set("follow_up", state.followUp);
  if (state.q.trim()) query.set("q", state.q.trim());

  const search = query.toString();
  history.replaceState(null, "", search ? `?${search}` : location.pathname);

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
      : "No emails yet. Run `python -m tracker sync` to import them from Gmail.";
  }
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
  $("result-count").textContent = `Couldn't load data (${error.message}). Is the server running?`;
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

  // Debounce: wait until typing pauses instead of sending a request per keystroke.
  let timer;
  $("search").addEventListener("input", (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => update({ q: event.target.value }), SEARCH_DELAY_MS);
  });
}

async function main() {
  wireUp();
  renderFilters();
  try {
    await loadSummary(); // sets `today`, which the table's follow-up column needs
    await loadEmails();
  } catch (error) {
    showError(error);
  }
}

main();
