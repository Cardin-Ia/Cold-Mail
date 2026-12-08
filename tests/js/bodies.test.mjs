// Mirrors tests/test_bodies.py for the JavaScript port.
import assert from "node:assert/strict";
import { test } from "node:test";

import { MAX_BODY_CHARS, TRUNCATED, extractText, htmlToText, splitQuoted } from "../../tracker/static/phone/bodies.js";

const b64url = (bytes) => Buffer.from(bytes).toString("base64url");
const part = (mimeType, body, charset = "utf-8", extra = {}) => ({
  mimeType,
  headers: [{ name: "Content-Type", value: `${mimeType}; charset="${charset}"` }, ...(extra.headers || [])],
  body: { data: b64url(typeof body === "string" ? Buffer.from(body, charset === "ISO-8859-1" ? "latin1" : "utf8") : body) },
  ...(extra.filename ? { filename: extra.filename } : {}),
});
const multipart = (mimeType, ...parts) => ({ mimeType, headers: [], body: { size: 0 }, parts });

test("plain text, preferred over HTML", () => {
  assert.equal(extractText(part("text/plain", "Hi Alex,\r\n\r\nThanks!\r\n")), "Hi Alex,\n\nThanks!");
  const alt = multipart("multipart/alternative", part("text/plain", "Plain"), part("text/html", "<p>HTML</p>"));
  assert.equal(extractText(alt), "Plain");
});

test("HTML-only email becomes text; attachments and returned emails are skipped", () => {
  const html = multipart("multipart/alternative", part("text/html", "<div>Hi Alex,</div><div><b>Sure</b> &amp; thanks!</div>"));
  assert.equal(extractText(html), "Hi Alex,\nSure & thanks!");
  const mixed = multipart("multipart/mixed",
    part("text/plain", "See attached."),
    part("text/plain", "notes", "utf-8", { filename: "notes.txt" }),
    part("text/plain", "more", "utf-8", { headers: [{ name: "Content-Disposition", value: "attachment" }] }));
  assert.equal(extractText(mixed), "See attached.");
  const returned = { ...multipart("message/rfc822", part("text/plain", "Hi Jane")) };
  assert.equal(extractText(multipart("multipart/report", part("text/plain", "Address not found"), returned)), "Address not found");
});

test("charsets", () => {
  assert.equal(extractText(part("text/plain", "Café", "ISO-8859-1")), "Café");
  assert.equal(extractText(part("text/plain", new Uint8Array([0x63, 0x61, 0x66, 0xc3, 0xa9, 0x20, 0xff]), "x-unknown")), "café �");
});

test("empty and very long bodies", () => {
  assert.equal(extractText({}), "");
  const text = extractText(part("text/plain", "x".repeat(MAX_BODY_CHARS + 500)));
  assert.equal(text.length, MAX_BODY_CHARS + TRUNCATED.length);
});

test("HTML to text", () => {
  const evil = "<html><head><title>t</title><style>p{color:red}</style></head><body>"
    + "<script>alert('x')</script><p>Hello <a href='https://x.example'>there</a></p><img src=x onerror=alert(1)></body></html>";
  assert.equal(htmlToText(evil), "Hello there");
  assert.equal(htmlToText("Line one<br>Line two<ul><li>First</li><li>Second</li></ul>5 &lt; 6&nbsp;&#33;"),
    "Line one\nLine two\n\n• First\n• Second\n\n5 < 6 !");
  assert.equal(htmlToText("<div>Hi Alex,</div><div><br></div><div>Sounds good.</div>\n<div>Jane</div>"),
    "Hi Alex,\n\nSounds good.\nJane");
  assert.equal(htmlToText("<p>Hi\n      Alex,\n   thanks</p>"), "Hi Alex, thanks");
  assert.equal(htmlToText('<a title="1 > 0">x</a> <!-- hidden --> y'), "x y");
});

test("split quoted replies", () => {
  const gmail = "Sounds great!\n\nJane\n\nOn Mon, Dec 1, 2026 at 9:00 AM Alex <alex@student.example> wrote:\n\n> Hi Jane,\n>\n> Call?";
  assert.deepEqual(splitQuoted(gmail), ["Sounds great!\n\nJane", "On Mon, Dec 1, 2026 at 9:00 AM Alex <alex@student.example> wrote:\n\n> Hi Jane,\n>\n> Call?"]);
  assert.deepEqual(splitQuoted("Got it.\n-----Original Message-----\nFrom: Alex"), ["Got it.", "-----Original Message-----\nFrom: Alex"]);
  assert.deepEqual(splitQuoted("Sure!\n\n> Can we talk?\n>\n> Alex"), ["Sure!", "> Can we talk?\n>\n> Alex"]);
  const inline = "> Do you take interns?\nYes.\n> When?\nJanuary.";
  assert.deepEqual(splitQuoted(inline), [inline, ""]);
  const outlook = "Thanks.\n\nFrom: Alex <a@b.example>\nSent: Monday\nTo: Jane";
  assert.equal(splitQuoted(outlook)[0], "Thanks.");
});
