// The phone app's data: kept on the phone, in the browser's IndexedDB.
//
// Dataset holds every email and its conversation in memory, like the SQLite
// tables in tracker/schema.sql. A few hundred emails is a few megabytes, so the
// whole dataset is saved as one record after each sync: simple, and atomic.
//
// localApi answers the same /api/... requests as the Python server (tracker/main.py),
// with the same JSON shapes, so the page's code (app.js) works unchanged.

import { splitQuoted } from "./bodies.js";
import { FollowUp, Status, dailySummary, followUpDate, followUpState, localDate } from "./rules.js";

export class Dataset {
  constructor(data = {}) {
    this.emails = data.emails || [];
    this.messages = data.messages || {}; // email id -> [message], oldest first
    this.lastSync = data.lastSync ?? null; // ms
    this.nextId = data.nextId || this.emails.length + 1;
  }

  toJSON() {
    return { emails: this.emails, messages: this.messages, lastSync: this.lastSync, nextId: this.nextId };
  }

  isTracked(gmailMessageId) {
    return this.emails.some((e) => e.gmailMessageId === gmailMessageId);
  }

  insertEmail(fields) {
    if (this.isTracked(fields.gmailMessageId)) return null;
    const email = { id: this.nextId++, status: Status.NO_REPLY, statusChangedAt: null, ...fields };
    this.emails.push(email);
    return email;
  }

  /** Record an outcome. Returns true if it changed. */
  setStatus(email, { status, changedAt }) {
    if (email.status === status && email.statusChangedAt === changedAt) return false;
    email.status = status;
    email.statusChangedAt = status === Status.NO_REPLY ? null : changedAt;
    return true;
  }

  trackedThreads() {
    return new Set(this.emails.map((e) => e.gmailThreadId));
  }

  emailsInThread(threadId) {
    return this.emails.filter((e) => e.gmailThreadId === threadId).sort((a, b) => a.sentAt - b.sentAt);
  }

  noReplyEmailsTo(addresses) {
    return this.emails.filter((e) => e.status === Status.NO_REPLY && addresses.has(e.contactEmail.toLowerCase()));
  }

  saveMessage(emailId, message) {
    const list = (this.messages[emailId] ||= []);
    const index = list.findIndex((m) => m.gmailMessageId === message.gmailMessageId);
    if (index >= 0) list[index] = message;
    else list.push(message);
    list.sort((a, b) => a.sentAt - b.sentAt || a.gmailMessageId.localeCompare(b.gmailMessageId));
  }

  threadsWithoutConversation() {
    return new Set(this.emails.filter((e) => !this.messages[e.id]?.length).map((e) => e.gmailThreadId));
  }
}

// --- The /api/... answers ----------------------------------------------------------------

/**
 * A search box's words, lowercased. Every one must appear (in any order);
 * "quoted words" must appear together, as a phrase.
 */
export function searchTerms(query) {
  const terms = [];
  for (const [, phrase, word] of query.toLowerCase().matchAll(/"([^"]*)"?|(\S+)/g)) {
    const term = (phrase ?? word).trim().replace(/\s+/g, " ");
    if (term) terms.push(term);
  }
  return terms;
}

const iso = (ms) => (ms === null ? null : new Date(ms).toISOString().replace(".000Z", "Z"));

/**
 * The words of a "Show emails that mention" box: separated by spaces or commas,
 * "quoted words" kept together. An email shows if it mentions any of them.
 */
export function topicTerms(text) {
  return searchTerms(text.replaceAll(",", " "));
}

/**
 * The server's JSON API, answered from a Dataset. `options()` gives the current
 * { timeZone, followUpDays, now, topics } so settings changes apply right away.
 * `topics` (from topicTerms) limits everything, summary included, to the emails
 * that mention any of them.
 */
export function localApi(dataset, options) {
  function emailOut(email, today, opts) {
    const due = followUpDate(email.sentAt, opts.timeZone, opts.followUpDays);
    const state = followUpState(email.status, due, today);
    return {
      id: email.id,
      company: email.company,
      contact_name: email.contactName,
      contact_email: email.contactEmail,
      subject: email.subject,
      sent_at: iso(email.sentAt),
      sent_on: localDate(email.sentAt, opts.timeZone),
      status: email.status,
      status_changed_at: iso(email.statusChangedAt),
      follow_up_on: state === FollowUp.NOT_NEEDED ? null : due,
      follow_up: state,
    };
  }

  // Everything searchable about an email, lowercased once per email and reused
  // until its conversation changes (searching runs on every pause in typing).
  const searchCache = new WeakMap();
  function searchText(email) {
    const messages = dataset.messages[email.id] || [];
    const cached = searchCache.get(email);
    if (cached && cached.messages === messages && cached.count === messages.length) return cached.text;
    const text = [
      email.company, email.contactEmail, email.contactName || "", email.subject,
      ...messages.map((m) => m.body),
    ].join("\n").toLowerCase();
    searchCache.set(email, { messages, count: messages.length, text });
    return text;
  }

  function matches(email, terms) {
    const text = searchText(email);
    return terms.every((term) => text.includes(term));
  }

  // What *you* wrote: the email's subject, who it went to, your email and follow-ups.
  // Topics match on this, not on replies, so a reply mentioning "internship"
  // doesn't pull an unrelated email in.
  const topicCache = new WeakMap();
  function topicText(email) {
    const messages = dataset.messages[email.id] || [];
    const cached = topicCache.get(email);
    if (cached && cached.messages === messages && cached.count === messages.length) return cached.text;
    const mine = messages.filter((m) => m.kind === "sent" || m.kind === "follow_up");
    const text = [
      email.company, email.contactEmail, email.contactName || "", email.subject, ...mine.map((m) => m.body),
    ].join("\n").toLowerCase();
    topicCache.set(email, { messages, count: messages.length, text });
    return text;
  }

  function inScope(email, topics) {
    if (!topics?.length) return true;
    const text = topicText(email);
    return topics.some((topic) => text.includes(topic));
  }

  return {
    async get(url) {
      const opts = options();
      const today = localDate(opts.now, opts.timeZone);
      const { pathname, searchParams } = new URL(url, "https://phone.invalid");
      const emails = dataset.emails.filter((e) => inScope(e, opts.topics));
      const newestFirst = [...emails].sort((a, b) => b.sentAt - a.sentAt || b.id - a.id);

      if (pathname === "/api/summary") {
        const s = dailySummary(emails, today, opts.timeZone, opts.followUpDays);
        const out = (list) => list.map((e) => emailOut(e, today, opts));
        return {
          today, mode: "phone", timezone: opts.timeZone, follow_up_days: opts.followUpDays,
          last_synced_at: iso(dataset.lastSync), sent_today: s.sentToday,
          replies_today: out(s.repliesToday), due_today: out(s.dueToday), overdue: out(s.overdue),
          total: s.total, replied: s.replied, bounced: s.bounced, reply_rate: s.replyRate,
        };
      }
      if (pathname === "/api/emails") {
        const status = searchParams.get("status");
        const terms = searchTerms(searchParams.get("q") || "");
        const followUp = searchParams.get("follow_up");
        const emails = newestFirst
          .filter((e) => !status || e.status === status)
          .filter((e) => !terms.length || matches(e, terms))
          .map((e) => emailOut(e, today, opts))
          .filter((e) => !followUp || e.follow_up === followUp);
        return { count: emails.length, emails };
      }
      const detail = /^\/api\/emails\/(\d+)$/.exec(pathname);
      if (detail) {
        const email = dataset.emails.find((e) => e.id === Number(detail[1]));
        if (!email) throw new Error("404 No email with this id");
        const messages = (dataset.messages[email.id] || []).map((m) => {
          const [body, quoted] = splitQuoted(m.body);
          return { kind: m.kind, sender: m.sender, recipients: m.recipients, sent_at: iso(m.sentAt), body, quoted };
        });
        return { ...emailOut(email, today, opts), messages };
      }
      throw new Error(`404 ${pathname}`);
    },
  };
}

// --- Saving on the phone (IndexedDB) -------------------------------------------------------

const DB_NAME = "cold-email-tracker";
const STORE = "kv";

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export async function load(key) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const request = db.transaction(STORE).objectStore(STORE).get(key);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export async function save(key, value) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).put(value, key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

export async function remove(key) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).delete(key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}
