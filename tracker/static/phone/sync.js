// Gmail -> rules -> the phone's own storage: a JavaScript port of tracker/sync.py.
// It talks to Gmail through a small interface (`api`), so tests pass a fake mailbox.
//
// One run:
//   1. Find new cold emails: sent messages matching the query that start a thread.
//   2. Find tracked threads that received mail since the last run.
//   3. Re-read those threads: decide each email's status and save its conversation.
//   4. Catch bounces that Gmail filed outside the original thread, by address.

import { extractText } from "./bodies.js";
import { Kind, Status, classifyThread, companyFromEmail, mergeOutcome, messageKind } from "./rules.js";

export const HEADERS = [
  "From", "To", "Subject", "Message-ID", "In-Reply-To", "References", "Content-Type",
  "Auto-Submitted", "X-Autoreply", "X-Autorespond", "Precedence", "X-Failed-Recipients",
];
export const OVERLAP_MS = 3600_000; // start an hour before the last run, in case of late mail
const BOUNCE_QUERY = "from:(mailer-daemon OR postmaster)";
const BOUNCE_WINDOW_MS = 3 * 24 * 3600_000;
const IGNORED_LABELS = ["DRAFT", "CHAT"];
const PARALLEL_REQUESTS = 6; // a phone on mobile data: several at once, not hundreds

// --- Parsing Gmail's JSON --------------------------------------------------------------

export function parseMessage(raw) {
  const headers = {};
  for (const h of raw.payload?.headers || []) {
    const name = h.name.toLowerCase();
    if (!(name in headers)) headers[name] = decodeHeaderValue(h.value);
  }
  const labels = new Set(raw.labelIds || []);
  return {
    id: raw.id,
    threadId: raw.threadId,
    labels,
    receivedAt: Number(raw.internalDate), // Gmail's own time, not the sender's Date header
    headers,
    body: extractText(raw.payload),
    fromMe: labels.has("SENT"),
  };
}

const ignored = (msg) => IGNORED_LABELS.some((label) => msg.labels.has(label));

export function forRules(msg) {
  const [first] = getAddresses(msg.headers.from || "");
  return { sentAt: msg.receivedAt, fromMe: msg.fromMe, sender: first ? first.address : "", headers: msg.headers };
}

/** RFC 2047 encoded words, like =?UTF-8?B?Q2Fmw6k=?=, to text. */
export function decodeHeaderValue(value) {
  return value
    .replace(/\?=\s+=\?/g, "?==?") // whitespace between encoded words isn't shown
    .replace(/=\?([^?]+)\?([BbQq])\?([^?]*)\?=/g, (match, charset, encoding, text) => {
      try {
        let bytes;
        if (encoding.toUpperCase() === "B") {
          bytes = Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
        } else {
          const decoded = text.replaceAll("_", " ").replace(/=([0-9A-Fa-f]{2})/g,
            (_, hex) => String.fromCharCode(parseInt(hex, 16)));
          bytes = Uint8Array.from(decoded, (c) => c.charCodeAt(0));
        }
        return new TextDecoder(charset.split("*")[0], { fatal: true }).decode(bytes);
      } catch {
        return match;
      }
    });
}

/**
 * Addresses in a To or From header, as [{ name, address }]. Splits on commas only
 * outside quotes and <>, because a name like "Doe, Jane" contains one.
 */
export function getAddresses(value) {
  const parts = [];
  let current = "";
  let quoted = false;
  let angle = false;
  for (const ch of value) {
    if (ch === '"' ) quoted = !quoted;
    else if (ch === "<" && !quoted) angle = true;
    else if (ch === ">" && !quoted) angle = false;
    if (ch === "," && !quoted && !angle) {
      parts.push(current);
      current = "";
    } else {
      current += ch;
    }
  }
  parts.push(current);
  const result = [];
  for (const part of parts) {
    const match = /^(.*)<([^<>]*)>\s*$/s.exec(part.trim());
    const name = match ? match[1].trim().replace(/^"(.*)"$/s, "$1").trim() : "";
    const address = (match ? match[2] : part).trim().toLowerCase();
    if (address.includes("@")) result.push({ name, address });
  }
  return result;
}

export function isColdEmail(msg, myAddress) {
  if (!msg.fromMe || ignored(msg)) return false;
  if (msg.headers["in-reply-to"] || msg.headers.references) return false;
  const [recipient] = getAddresses(msg.headers.to || "");
  return Boolean(recipient) && recipient.address !== myAddress.toLowerCase();
}

/** Run fn over items, `limit` at a time, keeping the order of the results. */
async function mapLimit(items, limit, fn) {
  const results = new Array(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const index = next++;
      results[index] = await fn(items[index]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return results;
}

// --- The sync ------------------------------------------------------------------------

/**
 * Bring `store` (a Dataset) up to date with Gmail. Safe to run any number of times.
 * `api`: myAddress(), listMessages(query), getMessage(id), getThread(id).
 */
export async function sync(api, store, { query, now, lookbackDays, onProgress = () => {} }) {
  const report = { newEmails: [], statusChanges: [], notCold: 0, threadsChecked: 0 };
  const last = store.lastSync;
  const since = Math.floor((last ? last - OVERLAP_MS : now - lookbackDays * 86_400_000) / 1000);
  const me = (await api.myAddress()).toLowerCase();
  const touched = new Set();

  // 1. New cold emails.
  onProgress("Looking for new emails…");
  const sentRefs = (await api.listMessages(`(${query}) after:${since}`)).filter((r) => !store.isTracked(r.id));
  const sent = await mapLimit(sentRefs, PARALLEL_REQUESTS, async (ref) => parseMessage(await api.getMessage(ref.id)));
  for (const msg of sent.sort((a, b) => a.receivedAt - b.receivedAt)) {
    if (!isColdEmail(msg, me)) {
      report.notCold += 1;
      continue;
    }
    const [{ name, address }] = getAddresses(msg.headers.to);
    store.insertEmail({
      gmailMessageId: msg.id,
      gmailThreadId: msg.threadId,
      company: companyFromEmail(address),
      contactName: name || null,
      contactEmail: address,
      subject: msg.headers.subject || "",
      sentAt: msg.receivedAt,
    });
    report.newEmails.push(name ? `${name} <${address}>` : address);
    touched.add(msg.threadId);
  }

  // 2. Tracked threads with new mail since the last run (a reply, or a follow-up
  //    you sent, which belongs in the conversation even before anyone answers),
  //    and emails whose conversation was never saved.
  const tracked = store.trackedThreads();
  for (const ref of await api.listMessages(`after:${since}`)) {
    if (tracked.has(ref.threadId)) touched.add(ref.threadId);
  }
  for (const threadId of store.threadsWithoutConversation()) touched.add(threadId);

  // 3. Re-read those threads.
  const threadIds = [...touched].sort();
  let done = 0;
  await mapLimit(threadIds, PARALLEL_REQUESTS, async (threadId) => {
    const raw = await api.getThread(threadId);
    reclassify(store, threadId, (raw.messages || []).map(parseMessage), report);
    report.threadsChecked += 1;
    done += 1;
    onProgress(`Reading conversations… ${done} of ${threadIds.length}`);
  });

  // 4. Bounces that landed outside the original thread.
  for (const ref of await api.listMessages(`${BOUNCE_QUERY} after:${since}`)) {
    if (tracked.has(ref.threadId)) continue;
    const bounce = parseMessage(await api.getMessage(ref.id));
    const failed = new Set(getAddresses(bounce.headers["x-failed-recipients"] || "").map((a) => a.address));
    for (const email of store.noReplyEmailsTo(failed)) {
      if (email.sentAt <= bounce.receivedAt && bounce.receivedAt <= email.sentAt + BOUNCE_WINDOW_MS) {
        if (store.setStatus(email, { status: Status.BOUNCED, changedAt: bounce.receivedAt })) {
          report.statusChanges.push([email.contactEmail, Status.BOUNCED]);
        }
      }
    }
  }

  store.lastSync = now;
  return report;
}

function reclassify(store, threadId, thread, report) {
  const usable = thread.filter((m) => !ignored(m));
  const rules = new Map(usable.map((m) => [m.id, forRules(m)]));
  for (const email of store.emailsInThread(threadId)) {
    const original = rules.get(email.gmailMessageId);
    if (!original) continue; // deleted from Gmail: keep what we already know
    const current = { status: email.status, changedAt: email.statusChangedAt };
    const outcome = mergeOutcome(current, classifyThread(original, [...rules.values()]));
    if (store.setStatus(email, outcome)) report.statusChanges.push([email.contactEmail, outcome.status]);

    for (const msg of usable) {
      const kind = msg.id === email.gmailMessageId ? Kind.SENT : messageKind(rules.get(msg.id), original);
      if (kind) {
        store.saveMessage(email.id, {
          gmailMessageId: msg.id,
          kind,
          sender: msg.headers.from || "",
          recipients: msg.headers.to || "",
          sentAt: msg.receivedAt,
          body: msg.body,
        });
      }
    }
  }
}
