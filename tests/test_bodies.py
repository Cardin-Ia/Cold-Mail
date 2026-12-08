"""Email bodies: Gmail's MIME tree to plain text, HTML to text, and quoted replies."""

import base64

from tracker.bodies import MAX_BODY_CHARS, TRUNCATED, extract_text, html_to_text, split_quoted


def b64url(data: bytes, padded: bool = False) -> str:
    encoded = base64.urlsafe_b64encode(data).decode()
    return encoded if padded else encoded.rstrip("=")  # Gmail may leave padding out


def part(mime: str, body: str | bytes, charset: str = "UTF-8", **extra) -> dict:
    raw = body.encode(charset) if isinstance(body, str) else body
    headers = [{"name": "Content-Type", "value": f'{mime}; charset="{charset}"'}]
    headers += extra.pop("headers", [])
    return {"mimeType": mime, "headers": headers, "body": {"data": b64url(raw)}, **extra}


def multipart(mime: str, *parts: dict) -> dict:
    return {"mimeType": mime, "headers": [], "body": {"size": 0}, "parts": list(parts)}


# --- extract_text ---------------------------------------------------------------


def test_plain_text_message():
    assert extract_text(part("text/plain", "Hi Alex,\r\n\r\nThanks!\r\n")) == "Hi Alex,\n\nThanks!"


def test_plain_text_is_preferred_over_the_html_version():
    payload = multipart(
        "multipart/alternative",
        part("text/plain", "Plain version"),
        part("text/html", "<p>HTML version</p>"),
    )
    assert extract_text(payload) == "Plain version"


def test_html_only_message_is_converted_to_text():
    payload = multipart(
        "multipart/alternative",
        part("text/html", "<div>Hi Alex,</div><div><b>Sure</b> &amp; thanks!</div>"),
    )
    assert extract_text(payload) == "Hi Alex,\nSure & thanks!"


def test_attachments_are_skipped():
    payload = multipart(
        "multipart/mixed",
        multipart("multipart/alternative", part("text/plain", "See attached.")),
        part("text/plain", "secret notes", filename="notes.txt"),
        part(
            "text/plain", "more", headers=[{"name": "Content-Disposition", "value": "attachment"}]
        ),
        {"mimeType": "application/pdf", "filename": "resume.pdf", "body": {"attachmentId": "a1"}},
    )
    assert extract_text(payload) == "See attached."


def test_the_original_email_inside_a_bounce_notice_is_not_shown_as_its_text():
    returned_email = multipart("multipart/alternative", part("text/plain", "Hi Jane, ..."))
    returned_email["mimeType"] = "message/rfc822"
    payload = multipart(
        "multipart/report",
        part("text/plain", "Address not found"),
        {"mimeType": "message/delivery-status", "body": {"data": b64url(b"Status: 5.1.1")}},
        returned_email,
    )
    assert extract_text(payload) == "Address not found"


def test_text_split_around_an_inline_image_is_joined():
    payload = multipart(
        "multipart/mixed",
        part("text/plain", "Before the picture"),
        {"mimeType": "image/png", "filename": "chart.png", "body": {"attachmentId": "a1"}},
        part("text/plain", "After the picture"),
    )
    assert extract_text(payload) == "Before the picture\n\nAfter the picture"


def test_the_declared_charset_is_used():
    assert extract_text(part("text/plain", "Café", charset="ISO-8859-1")) == "Café"


def test_a_mislabeled_charset_does_not_crash():
    payload = part("text/plain", b"caf\xc3\xa9 \xff", charset="x-unknown")
    assert extract_text(payload) == "café �"


def test_padded_and_unpadded_base64_both_work():
    for padded in (True, False):
        payload = {"mimeType": "text/plain", "body": {"data": b64url(b"Hi!", padded=padded)}}
        assert extract_text(payload) == "Hi!"


def test_message_without_text_is_empty():
    assert extract_text({"mimeType": "text/plain", "body": {"size": 0}}) == ""
    assert extract_text({}) == ""  # format=metadata has no body at all


def test_very_long_bodies_are_truncated():
    text = extract_text(part("text/plain", "x" * (MAX_BODY_CHARS + 500)))
    assert len(text) == MAX_BODY_CHARS + len(TRUNCATED)
    assert text.endswith(TRUNCATED)


# --- html_to_text ---------------------------------------------------------------


def test_html_scripts_styles_and_tags_never_reach_the_text():
    html = (
        "<html><head><title>t</title><style>p{color:red}</style></head><body>"
        "<script>alert('x')</script><p>Hello <a href='https://x.example'>there</a></p>"
        "<img src=x onerror=alert(1)></body></html>"
    )
    assert html_to_text(html) == "Hello there"


def test_html_line_breaks_lists_and_entities():
    html = "Line one<br>Line two<ul><li>First</li><li>Second</li></ul>5 &lt; 6&nbsp;&#33;"
    assert html_to_text(html) == "Line one\nLine two\n\n• First\n• Second\n\n5 < 6 !"


def test_gmail_html_one_div_per_line_and_blank_lines():
    html = "<div>Hi Alex,</div><div><br></div><div>Sounds good.</div>\n<div>Jane</div>"
    assert html_to_text(html) == "Hi Alex,\n\nSounds good.\nJane"


def test_source_formatting_whitespace_collapses_like_in_a_browser():
    assert html_to_text("<p>Hi\n      Alex,\n   thanks</p>") == "Hi Alex, thanks"


# --- split_quoted ---------------------------------------------------------------


GMAIL_REPLY = """Sounds great, talk Thursday!

Jane

On Mon, Dec 1, 2026 at 9:00 AM Alex Morgan <alex@student.example> wrote:

> Hi Jane,
>
> Would you have 15 minutes for a call?"""


def test_gmail_style_quote_is_split_off():
    new, quoted = split_quoted(GMAIL_REPLY)
    assert new == "Sounds great, talk Thursday!\n\nJane"
    assert quoted.startswith("On Mon, Dec 1, 2026")
    assert quoted.endswith("15 minutes for a call?")


def test_attribution_wrapped_over_two_lines():
    text = (
        "Yes!\n\nOn Mon, Dec 1, 2026 at 9:00 AM Alex Morgan <\nalex@student.example> wrote:\n> Hi"
    )
    assert split_quoted(text) == ("Yes!", "On Mon, Dec 1, 2026 at 9:00 AM Alex Morgan <\n"
                                  "alex@student.example> wrote:\n> Hi")  # fmt: skip


def test_outlook_style_quote_is_split_off():
    text = (
        "Thanks, will do.\n\n________________________________\n"
        "From: Alex Morgan <alex@student.example>\nSent: Monday, December 1, 2026 9:00 AM\n"
        "To: Jane Doe\nSubject: Internship inquiry\n\nHi Jane,"
    )
    new, quoted = split_quoted(text)
    assert new == "Thanks, will do.\n\n________________________________"
    assert quoted.startswith("From: Alex Morgan")


def test_original_message_separator():
    new, quoted = split_quoted("Got it.\n-----Original Message-----\nFrom: Alex")
    assert (new, quoted) == ("Got it.", "-----Original Message-----\nFrom: Alex")


def test_trailing_block_of_quoted_lines():
    assert split_quoted("Sure!\n\n> Can we talk?\n>\n> Alex") == (
        "Sure!",
        "> Can we talk?\n>\n> Alex",
    )


def test_answers_written_between_quoted_lines_are_not_hidden():
    text = "> Do you take interns?\nYes, in summer.\n> When do applications open?\nIn January."
    assert split_quoted(text) == (text, "")


def test_nothing_is_hidden_when_the_quote_marker_is_at_the_top():
    text = "On Mon, Dec 1, 2026 at 9:00 AM Alex wrote:\n> Hi\nAnswers inline above."
    assert split_quoted(text) == (text, "")


def test_message_without_a_quote():
    text = "Hi Jane,\n\nOn Tuesday I wrote a parser, and it worked."
    assert split_quoted(text) == (text, "")
