// Mirrors tests/test_status.py and tests/test_companies.py for the JavaScript port.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  FollowUp, Kind, Status, addDays, classifyThread, companyFromEmail, dailySummary,
  followUpDate, followUpState, isAutoReply, isBounce, localDate, mergeOutcome, messageKind,
} from "../../tracker/static/phone/rules.js";

const PACIFIC = "America/Los_Angeles";
const SENT = Date.UTC(2026, 11, 1, 17, 0); // Dec 1, 9:00 am Pacific
const ORIGINAL_ID = "<cold-1@mail.gmail.com>";
const hours = (n) => SENT + n * 3600_000;
const original = () => ({ sentAt: SENT, fromMe: true, sender: "", headers: { "message-id": ORIGINAL_ID } });
const reply = (h = 5, headers = {}) => ({
  sentAt: hours(h), fromMe: false, sender: "jane@acme.example", headers: { "in-reply-to": ORIGINAL_ID, ...headers },
});
const bounce = (h = 0.01) => ({
  sentAt: hours(h), fromMe: false, sender: "mailer-daemon@googlemail.com",
  headers: { "x-failed-recipients": "jane@acme.example", "auto-submitted": "auto-replied" },
});
const followUp = (h = 24 * 7) => ({ sentAt: hours(h), fromMe: true, sender: "", headers: { "in-reply-to": ORIGINAL_ID } });

test("message kinds", () => {
  assert.equal(messageKind(reply(), original()), Kind.REPLY);
  assert.equal(messageKind(reply(5, { "auto-submitted": "auto-replied" }), original()), Kind.AUTO_REPLY);
  assert.equal(messageKind(bounce(), original()), Kind.BOUNCE);
  assert.equal(messageKind(followUp(), original()), Kind.FOLLOW_UP);
  assert.equal(messageKind(reply(5, { "in-reply-to": "<other@x>" }), original()), null);
  assert.equal(messageKind(reply(-1), original()), null);
  const nextColdEmail = { sentAt: hours(1), fromMe: true, sender: "", headers: { "message-id": "<cold-2@x>" } };
  assert.equal(messageKind(nextColdEmail, original()), null);
});

test("classify a thread: replies beat bounces; auto-replies and follow-ups don't count", () => {
  assert.deepEqual(classifyThread(original(), [original()]), { status: Status.NO_REPLY, changedAt: null });
  assert.deepEqual(classifyThread(original(), [original(), reply(5)]), { status: Status.REPLIED, changedAt: hours(5) });
  assert.deepEqual(classifyThread(original(), [bounce(), reply(30)]), { status: Status.REPLIED, changedAt: hours(30) });
  assert.deepEqual(classifyThread(original(), [bounce(0.05)]), { status: Status.BOUNCED, changedAt: hours(0.05) });
  assert.equal(classifyThread(original(), [followUp(), reply(1, { "x-autoreply": "yes" })]).status, Status.NO_REPLY);
});

test("bounce and auto-reply markers", () => {
  const msg = (headers, sender = "x@y.example") => ({ sentAt: SENT, fromMe: false, sender, headers });
  assert.ok(isBounce(msg({}, "postmaster@acme.example")));
  assert.ok(isBounce(msg({ "content-type": "multipart/report; report-type=delivery-status" })));
  assert.ok(!isBounce(msg({})));
  assert.ok(isAutoReply(msg({ precedence: "auto_reply" })));
  assert.ok(!isAutoReply(msg({ "auto-submitted": "no" })));
});

test("statuses only move forward", () => {
  const replied = { status: Status.REPLIED, changedAt: hours(5) };
  const none = { status: Status.NO_REPLY, changedAt: null };
  assert.equal(mergeOutcome(replied, none), replied);
  assert.equal(mergeOutcome(none, replied), replied);
});

test("follow-up dates use the local calendar day, across daylight saving", () => {
  // 11:30 pm Pacific on Mar 1 is already Mar 2 in UTC.
  assert.equal(followUpDate(Date.UTC(2026, 2, 2, 7, 30), PACIFIC), "2026-03-08");
  // Sent the evening before clocks change (Mar 8, 2026): still 7 calendar days.
  assert.equal(followUpDate(Date.UTC(2026, 2, 8, 6, 30), PACIFIC), "2026-03-14");
  assert.equal(localDate(SENT, PACIFIC), "2026-12-01");
  assert.equal(addDays("2026-12-28", 7), "2027-01-04");
});

test("follow-up state on days 6, 7 and 8", () => {
  assert.equal(followUpState(Status.NO_REPLY, "2026-12-08", "2026-12-07"), FollowUp.UPCOMING);
  assert.equal(followUpState(Status.NO_REPLY, "2026-12-08", "2026-12-08"), FollowUp.DUE);
  assert.equal(followUpState(Status.NO_REPLY, "2026-12-08", "2026-12-09"), FollowUp.OVERDUE);
  assert.equal(followUpState(Status.REPLIED, "2026-12-08", "2026-12-09"), FollowUp.NOT_NEEDED);
});

test("daily summary", () => {
  const email = (id, sentAt, status = Status.NO_REPLY, statusChangedAt = null) =>
    ({ id, sentAt, status, statusChangedAt });
  const today = "2026-12-08";
  const emails = [
    email(1, SENT), // due today
    email(2, SENT - 3 * 86_400_000), // overdue
    email(3, Date.UTC(2026, 11, 6, 17), Status.REPLIED, Date.UTC(2026, 11, 8, 18)), // replied today
    email(4, Date.UTC(2026, 11, 8, 17)), // sent today
    email(5, SENT, Status.BOUNCED, hours(0.1)),
  ];
  const s = dailySummary(emails, today, PACIFIC);
  assert.deepEqual(s.dueToday.map((e) => e.id), [1]);
  assert.deepEqual(s.overdue.map((e) => e.id), [2]);
  assert.deepEqual(s.repliesToday.map((e) => e.id), [3]);
  assert.equal(s.sentToday, 1);
  assert.equal(s.replyRate, 1 / 4);
});

test("company names from addresses", () => {
  assert.equal(companyFromEmail("jane@jobs.acme.com"), "Acme");
  assert.equal(companyFromEmail("x@two-sigma.com"), "Two Sigma");
  assert.equal(companyFromEmail("x@ibm.com"), "IBM");
  assert.equal(companyFromEmail("x@deepmind.co.uk"), "Deepmind");
  assert.equal(companyFromEmail("friend@gmail.com"), "gmail.com");
  assert.equal(companyFromEmail("nobody@"), "Unknown");
});
