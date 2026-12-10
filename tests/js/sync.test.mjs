// Mirrors tests/test_sync.py: the phone's sync, against a fake mailbox.
import assert from "node:assert/strict";
import { test } from "node:test";

import { Status } from "../../tracker/static/phone/rules.js";
import { Dataset, localApi, searchTerms, topicTerms } from "../../tracker/static/phone/store.js";
import { decodeHeaderValue, getAddresses, sync } from "../../tracker/static/phone/sync.js";

const ME = "alex@student.example";
const DAY = 86_400_000;
const NOW = Date.UTC(2026, 11, 8, 20);
const b64 = (text) => Buffer.from(text).toString("base64url");

class FakeGmail {
  constructor() { this.messages = []; this.calls = 0; }
  add({ id, thread, from = ME, to = "", subject = "Hi", at, labels, body = "", headers = {} }) {
    const all = { From: from, To: to, Subject: subject, "Message-ID": `<${id}@x>`, ...headers };
    this.messages.push({
      id, threadId: thread, internalDate: String(at),
      labelIds: labels || (from === ME ? ["SENT"] : ["INBOX"]),
      payload: {
        mimeType: "text/plain",
        headers: Object.entries(all).map(([name, value]) => ({ name, value })),
        body: { data: b64(body) },
      },
    });
  }
  async myAddress() { return ME; }
  async listMessages(query) {
    this.calls += 1;
    const after = Number(/after:(\d+)/.exec(query)[1]) * 1000;
    return this.messages
      .filter((m) => Number(m.internalDate) >= after)
      .filter((m) => {
        if (query.includes("-in:sent")) return !m.labelIds.includes("SENT");
        if (query.includes("in:sent")) return m.labelIds.includes("SENT");
        if (query.includes("mailer-daemon")) return /mailer-daemon|postmaster/.test(m.payload.headers[0].value);
        return true;
      })
      .map(({ id, threadId }) => ({ id, threadId }));
  }
  async getMessage(id) { return this.messages.find((m) => m.id === id); }
  async getThread(id) { return { id, messages: this.messages.filter((m) => m.threadId === id) }; }
}

const run = (gmail, store, now = NOW) => sync(gmail, store, { query: "in:sent", now, lookbackDays: 60 });
const options = () => ({ timeZone: "America/Los_Angeles", followUpDays: 7, now: NOW });

function mailbox() {
  const gmail = new FakeGmail();
  gmail.add({ id: "c1", thread: "t1", to: '"Doe, Jane" <Jane@Acme.example>', subject: "Internship", at: NOW - 3 * DAY, body: "Hi Jane" });
  gmail.add({ id: "c2", thread: "t2", to: "bob@initech.example", at: NOW - 2 * DAY });
  gmail.add({ id: "note", thread: "t3", to: ME, at: NOW - DAY }); // a note to myself
  gmail.add({ id: "fwd", thread: "t4", to: "x@y.example", at: NOW - DAY, headers: { "In-Reply-To": "<other@x>" } });
  return gmail;
}

test("finds cold emails, skips notes to self and replies", async () => {
  const gmail = mailbox();
  const store = new Dataset();
  const report = await run(gmail, store);
  assert.deepEqual(report.newEmails, ["Doe, Jane <jane@acme.example>", "bob@initech.example"]);
  assert.equal(report.notCold, 2);
  const [jane] = store.emails;
  assert.equal(jane.company, "Acme");
  assert.equal(jane.contactName, "Doe, Jane");
  assert.equal(store.lastSync, NOW);
  assert.deepEqual(store.messages[jane.id].map((m) => m.kind), ["sent"]);
});

test("a reply marks the email replied and is saved; running again changes nothing", async () => {
  const gmail = mailbox();
  const store = new Dataset();
  await run(gmail, store);
  gmail.add({
    id: "r1", thread: "t1", from: "Jane <jane@acme.example>", to: ME, at: NOW + 1800_000,
    headers: { "In-Reply-To": "<c1@x>" }, body: "Sure!\n\nOn Mon, Alex wrote:\n> Hi Jane",
  });
  const report = await run(gmail, store, NOW + 3600_000);
  assert.deepEqual(report.statusChanges, [["jane@acme.example", Status.REPLIED]]);
  assert.equal(store.emails[0].status, Status.REPLIED);
  assert.equal(store.emails[0].statusChangedAt, NOW + 1800_000);

  const again = await run(gmail, store, NOW + 7200_000);
  assert.deepEqual([again.newEmails, again.statusChanges], [[], []]);

  const detail = await localApi(store, options).get("/api/emails/1");
  assert.deepEqual(detail.messages.map((m) => [m.kind, m.body, m.quoted]), [
    ["sent", "Hi Jane", ""],
    ["reply", "Sure!", "On Mon, Alex wrote:\n> Hi Jane"],
  ]);
});

test("a bounce in its own thread is matched by address", async () => {
  const gmail = mailbox();
  const store = new Dataset();
  await run(gmail, store);
  gmail.add({
    id: "b1", thread: "t9", from: "Mail Delivery Subsystem <mailer-daemon@googlemail.com>", to: ME,
    at: NOW + 1800_000, headers: { "X-Failed-Recipients": "bob@initech.example" },
  });
  await run(gmail, store, NOW + 3600_000);
  assert.equal(store.emails[1].status, Status.BOUNCED);
});

test("the local API answers like the server", async () => {
  const gmail = mailbox();
  const store = new Dataset();
  await run(gmail, store);
  const api = localApi(store, options);
  const summary = await api.get("/api/summary");
  assert.equal(summary.mode, "phone");
  assert.equal(summary.today, "2026-12-08");
  assert.equal(summary.total, 2);
  assert.equal(summary.last_synced_at, "2026-12-08T20:00:00Z");
  const list = await api.get("/api/emails?q=initech");
  assert.deepEqual(list.emails.map((e) => e.contact_email), ["bob@initech.example"]);
  assert.equal(list.emails[0].follow_up_on, "2026-12-13");
  assert.equal((await api.get("/api/emails?status=replied")).count, 0);
  await assert.rejects(api.get("/api/emails/99"), /404/);
});

test("the dataset survives a JSON round trip", async () => {
  const store = new Dataset();
  await run(mailbox(), store);
  const copy = new Dataset(JSON.parse(JSON.stringify(store)));
  assert.deepEqual(copy.toJSON(), store.toJSON());
  assert.equal(copy.insertEmail({ gmailMessageId: "new", gmailThreadId: "tn", sentAt: NOW }).id, 3);
});

test("header helpers", () => {
  assert.equal(decodeHeaderValue("=?UTF-8?B?Q2Fmw6k=?= =?UTF-8?Q?_ol=C3=A9?="), "Café olé");
  assert.equal(decodeHeaderValue("=?bogus?B?!!!?="), "=?bogus?B?!!!?=");
  assert.deepEqual(getAddresses('"Doe, Jane" <jane@a.example>, bob@b.example'),
    [{ name: "Doe, Jane", address: "jane@a.example" }, { name: "", address: "bob@b.example" }]);
});

test("search: any words, in any order, anywhere in the conversation", async () => {
  const gmail = mailbox();
  gmail.messages[0].payload.body.data = b64("Hi Jane,\n\nI loved your talk on Data Pipelines. Any summer roles?");
  gmail.add({
    id: "r1", thread: "t1", from: "jane@acme.example", to: ME, at: NOW - 3600_000,
    headers: { "In-Reply-To": "<c1@x>" }, body: "Send me your resume!",
  });
  const store = new Dataset();
  await run(gmail, store);
  const api = localApi(store, options);
  const found = async (q) => (await api.get(`/api/emails?q=${encodeURIComponent(q)}`)).emails.map((e) => e.contact_email);
  assert.deepEqual(await found("pipelines"), ["jane@acme.example"]); // in what I sent
  assert.deepEqual(await found("RESUME"), ["jane@acme.example"]); // in their reply
  assert.deepEqual(await found("summer acme"), ["jane@acme.example"]); // body + company
  assert.deepEqual(await found("summer initech"), []); // every word must match
  assert.deepEqual(await found('"summer roles"'), ["jane@acme.example"]);
  assert.deepEqual(await found('"roles summer"'), []); // a phrase keeps its order
  assert.equal((await api.get("/api/emails?q=%20%20")).count, 2);
});

test("search terms", () => {
  assert.deepEqual(searchTerms('  Data   "summer  roles" -x "unclosed phrase'), ["data", "summer roles", "-x", "unclosed phrase"]);
  assert.deepEqual(searchTerms('""'), []);
});

test("show emails that mention any of some words: what I wrote, not their replies", async () => {
  const gmail = mailbox();
  gmail.messages[0].payload.body.data = b64("Hi Jane, any summer internship openings?");
  gmail.messages[1].payload.body.data = b64("Hi Bob, want to grab coffee?");
  gmail.add({
    id: "r2", thread: "t2", from: "bob@initech.example", to: ME, at: NOW - 3600_000,
    headers: { "In-Reply-To": "<c2@x>" }, body: "Sure! Also, we have an internship.",
  });
  const store = new Dataset();
  await run(gmail, store);
  let topics = [];
  const api = localApi(store, () => ({ ...options(), topics }));
  const shown = async () => (await api.get("/api/emails")).emails.map((e) => e.contact_email);

  assert.equal((await shown()).length, 2); // empty: everything
  topics = topicTerms("internship");
  assert.deepEqual(await shown(), ["jane@acme.example"]); // Bob's *reply* says it; he doesn't count
  topics = topicTerms("internship, coffee");
  assert.equal((await shown()).length, 2); // any of the words
  topics = topicTerms("INITECH");
  assert.deepEqual(await shown(), ["bob@initech.example"]); // who it went to counts
  topics = topicTerms("research");
  assert.deepEqual(await shown(), []);
  const summary = await api.get("/api/summary");
  assert.equal(summary.total, 0); // the summary follows the filter
});

test("topic words", () => {
  assert.deepEqual(topicTerms("intern, co-op,research \"product manager\""), ["intern", "co-op", "research", "product manager"]);
  assert.deepEqual(topicTerms(" , "), []);
});
