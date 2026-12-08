// The tracker's rules for the phone app: a JavaScript port of tracker/status.py
// and tracker/companies.py. Pure functions, like the originals: no network,
// storage or clock. tests/js/rules.test.mjs mirrors the Python tests, so the two
// versions are held to the same behavior.
//
// Times are milliseconds since 1970 (UTC). Calendar days are "YYYY-MM-DD" strings,
// which compare correctly as strings.

export const DEFAULT_FOLLOW_UP_DAYS = 7;
export const Status = { NO_REPLY: "no_reply", REPLIED: "replied", BOUNCED: "bounced" };
export const FollowUp = { NOT_NEEDED: "not_needed", UPCOMING: "upcoming", DUE: "due", OVERDUE: "overdue" };
export const Kind = {
  SENT: "sent", FOLLOW_UP: "follow_up", REPLY: "reply", AUTO_REPLY: "auto_reply", BOUNCE: "bounce",
};

const BOUNCE_SENDERS = ["mailer-daemon@", "postmaster@"];
const MESSAGE_ID = /<[^<>\s]+>/g;

// A message, reduced to what the rules need:
// { sentAt, fromMe, sender (lowercase address), headers: { lowercase name: value } }
const header = (msg, name) => msg.headers?.[name] ?? "";

// --- Classifying a thread ---------------------------------------------------------

export function isBounce(msg) {
  if (msg.fromMe) return false;
  if (BOUNCE_SENDERS.some((prefix) => (msg.sender || "").startsWith(prefix))) return true;
  if (header(msg, "x-failed-recipients")) return true;
  const contentType = header(msg, "content-type").toLowerCase();
  return contentType.includes("multipart/report") && contentType.includes("delivery-status");
}

export function isAutoReply(msg) {
  // RFC 3834: any Auto-Submitted value other than "no" means a machine sent it.
  const autoSubmitted = header(msg, "auto-submitted").split(";")[0].trim().toLowerCase();
  if (autoSubmitted && autoSubmitted !== "no") return true;
  if (header(msg, "x-autoreply") || header(msg, "x-autorespond")) return true;
  return header(msg, "precedence").trim().toLowerCase() === "auto_reply";
}

export function messageIds(value) {
  return new Set(value.match(MESSAGE_ID) || []);
}

/** Is `msg` part of the conversation `original` started? (See status.answers.) */
export function answers(msg, original) {
  const originalId = header(original, "message-id").trim();
  if (!originalId) return true;
  const referenced = messageIds(`${header(msg, "in-reply-to")} ${header(msg, "references")}`);
  return referenced.size === 0 || referenced.has(originalId);
}

/** The part `msg` plays in the conversation `original` started, or null. */
export function messageKind(msg, original) {
  if (msg.sentAt < original.sentAt || !answers(msg, original)) return null;
  if (msg.fromMe) {
    // Without reply headers, a message of yours is another cold email in this thread.
    const replyingTo = messageIds(`${header(msg, "in-reply-to")} ${header(msg, "references")}`);
    return replyingTo.size ? Kind.FOLLOW_UP : null;
  }
  if (isBounce(msg)) return Kind.BOUNCE;
  if (isAutoReply(msg)) return Kind.AUTO_REPLY;
  return Kind.REPLY;
}

/** { status, changedAt } for the cold email `original`. A reply wins over a bounce. */
export function classifyThread(original, thread) {
  let firstReply = null;
  let firstBounce = null;
  for (const msg of [...thread].sort((a, b) => a.sentAt - b.sentAt)) {
    const kind = messageKind(msg, original);
    if (kind === Kind.REPLY) firstReply ??= msg.sentAt;
    else if (kind === Kind.BOUNCE) firstBounce ??= msg.sentAt;
  }
  if (firstReply !== null) return { status: Status.REPLIED, changedAt: firstReply };
  if (firstBounce !== null) return { status: Status.BOUNCED, changedAt: firstBounce };
  return { status: Status.NO_REPLY, changedAt: null };
}

const PROGRESS = { no_reply: 0, bounced: 1, replied: 2 };

/** Statuses only move forward: no reply -> bounced -> replied. */
export function mergeOutcome(current, next) {
  return PROGRESS[next.status] >= PROGRESS[current.status] ? next : current;
}

// --- Dates --------------------------------------------------------------------------

const dayFormats = new Map();

/** The calendar date of a moment in a timezone, as "YYYY-MM-DD". */
export function localDate(ms, timeZone) {
  if (!dayFormats.has(timeZone)) {
    // en-CA formats dates as YYYY-MM-DD.
    dayFormats.set(
      timeZone,
      new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }),
    );
  }
  return dayFormats.get(timeZone).format(ms);
}

/** Calendar-day arithmetic, so daylight saving can't shift the result. */
export function addDays(isoDay, days) {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + days)).toISOString().slice(0, 10);
}

export function followUpDate(sentAt, timeZone, days = DEFAULT_FOLLOW_UP_DAYS) {
  return addDays(localDate(sentAt, timeZone), days);
}

export function followUpState(status, followUpOn, today) {
  if (status !== Status.NO_REPLY) return FollowUp.NOT_NEEDED;
  if (today < followUpOn) return FollowUp.UPCOMING;
  if (today === followUpOn) return FollowUp.DUE;
  return FollowUp.OVERDUE;
}

// --- Daily summary ------------------------------------------------------------------

export function dailySummary(emails, today, timeZone, followUpDays = DEFAULT_FOLLOW_UP_DAYS) {
  const needing = (state) =>
    emails
      .filter((e) => followUpState(e.status, followUpDate(e.sentAt, timeZone, followUpDays), today) === state)
      .sort((a, b) => a.sentAt - b.sentAt);
  const repliesToday = emails
    .filter((e) => e.status === Status.REPLIED && e.statusChangedAt !== null
      && localDate(e.statusChangedAt, timeZone) === today)
    .sort((a, b) => b.statusChangedAt - a.statusChangedAt);
  const replied = emails.filter((e) => e.status === Status.REPLIED).length;
  const bounced = emails.filter((e) => e.status === Status.BOUNCED).length;
  const delivered = emails.length - bounced;
  return {
    today,
    sentToday: emails.filter((e) => localDate(e.sentAt, timeZone) === today).length,
    repliesToday,
    dueToday: needing(FollowUp.DUE),
    overdue: needing(FollowUp.OVERDUE),
    total: emails.length,
    replied,
    bounced,
    replyRate: delivered ? replied / delivered : null,
  };
}

// --- Company names ------------------------------------------------------------------

const PERSONAL_EMAIL_DOMAINS = new Set([
  "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
  "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
]);
const TWO_LABEL_SUFFIXES = new Set([
  "co.uk", "ac.uk", "org.uk", "com.au", "edu.au", "co.nz", "co.jp", "co.in", "co.kr",
  "com.br", "com.sg", "com.hk", "com.cn", "com.mx",
]);

/** jane@jobs.acme.com -> "Acme" (see tracker/companies.py). */
export function companyFromEmail(address) {
  const domain = address.slice(address.lastIndexOf("@") + 1).trim().toLowerCase().replace(/\.+$/, "");
  if (!domain) return "Unknown";
  if (PERSONAL_EMAIL_DOMAINS.has(domain)) return domain;
  const labels = domain.split(".");
  const suffixLength = TWO_LABEL_SUFFIXES.has(labels.slice(-2).join(".")) ? 2 : 1;
  if (labels.length <= suffixLength) return domain;
  const words = labels[labels.length - suffixLength - 1].split(/[-_]+/).filter(Boolean);
  if (words.length === 1 && words[0].length <= 3) return words[0].toUpperCase();
  return words.map((w) => w[0].toUpperCase() + w.slice(1)).join(" ");
}
