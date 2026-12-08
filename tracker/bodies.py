"""Turning email bodies into plain text, and finding the quoted part of a reply.

Pure functions using only the standard library. The output is always plain
text: HTML emails are converted, never stored or displayed as HTML, so a
crafted email can't put markup or scripts on the page.
"""

from __future__ import annotations

import base64
import binascii
import re
from html.parser import HTMLParser

MAX_BODY_CHARS = 20_000  # a cold email conversation is far shorter; this caps a runaway one
MAX_HTML_CHARS = 200_000  # parse at most this much HTML
TRUNCATED = "\n\n[… truncated]"


# --- Gmail's MIME tree -> text ----------------------------------------------------


def extract_text(payload: dict) -> str:
    """The readable text of a message, from the `payload` Gmail returns with format=full.

    An email is a tree of MIME parts: typically a plain-text and an HTML version
    of the same text (multipart/alternative), plus attachments. Use the plain-text
    parts; if there are none, convert the HTML ones. Attachments, and emails
    attached to emails (message/rfc822, as in bounce notices), are skipped.
    """
    plain: list[str] = []
    html: list[str] = []
    for part in _text_parts(payload):
        text = _decode_body(part)
        if text is None:
            continue
        (plain if part.get("mimeType", "").lower() == "text/plain" else html).append(text)

    if plain:
        text = "\n\n".join(plain)
    elif html:
        text = "\n\n".join(html_to_text(h) for h in html)
    else:
        return ""
    return _tidy(text)


def _text_parts(part: dict):
    """Yield the text/plain and text/html leaves that aren't attachments, in order."""
    mime = part.get("mimeType", "").lower()
    if mime.startswith("multipart/"):
        for child in part.get("parts", []):
            yield from _text_parts(child)
    elif mime in ("text/plain", "text/html") and not _is_attachment(part):
        yield part


def _is_attachment(part: dict) -> bool:
    if part.get("filename"):
        return True
    disposition = _header(part, "content-disposition")
    return disposition.lower().startswith("attachment")


def _header(part: dict, name: str) -> str:
    for header in part.get("headers", []):
        if header.get("name", "").lower() == name:
            return header.get("value", "")
    return ""


_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)


def _decode_body(part: dict) -> str | None:
    """Base64url data -> text, using the part's declared charset.

    Gmail removes the transfer encoding (quoted-printable, base64) but leaves the
    bytes in the sender's charset. Large parts come as a separate attachment
    download instead of `data`; those are skipped.
    """
    data = part.get("body", {}).get("data")
    if not data:
        return None
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return None
    match = _CHARSET.search(_header(part, "content-type"))
    charset = match.group(1) if match else "utf-8"
    try:
        return raw.decode(charset)
    except (LookupError, UnicodeDecodeError):  # unknown or mislabeled charset
        return raw.decode("utf-8", errors="replace")


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > MAX_BODY_CHARS:
        text = text[:MAX_BODY_CHARS].rstrip() + TRUNCATED
    return text


# --- HTML -> text ---------------------------------------------------------------


class _TextExtractor(HTMLParser):
    """Collects the visible text of an HTML document, with line breaks like a browser's.

    Gmail writes each line of an email as a <div>, so a div ends a line; a <p> or a
    list is set apart by a blank line. Breaks don't stack: "</div><div>" is one.
    """

    LINES = frozenset({"div", "li", "tr", "pre", "hr", "section", "article", "header", "footer"})
    PARAGRAPHS = frozenset({"p", "ul", "ol", "table", "blockquote", "h1", "h2", "h3", "h4"})
    HIDDEN = frozenset({"script", "style", "head", "title", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)  # &amp; -> &, &nbsp; -> no-break space
        self.chunks: list[str] = []
        self._hidden_depth = 0
        self._newlines = 2  # line breaks at the end of the text so far; the start counts as many

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.HIDDEN:
            self._hidden_depth += 1
        elif tag == "br":
            self._break()
        else:
            self._block(tag)
            if tag == "li":
                self._text("• ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN:
            self._hidden_depth = max(0, self._hidden_depth - 1)
        else:
            self._block(tag)

    def handle_data(self, data: str) -> None:
        if not self._hidden_depth:
            # Like a browser: whitespace in the source collapses to one space.
            self._text(re.sub(r"\s+", " ", data))

    def _block(self, tag: str) -> None:
        wanted = 2 if tag in self.PARAGRAPHS else 1 if tag in self.LINES else 0
        while self._newlines < wanted:
            self._break()

    def _break(self) -> None:
        self.chunks.append("\n")
        self._newlines += 1

    def _text(self, text: str) -> None:
        self.chunks.append(text)
        if text.strip():
            self._newlines = 0


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html[:MAX_HTML_CHARS])
    parser.close()
    text = "".join(parser.chunks).replace("\xa0", " ")
    lines = (line.strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# --- Quoted text ----------------------------------------------------------------

# "On Mon, Dec 1, 2026 at 9:00 AM Jane Doe <jane@acme.com> wrote:" (Gmail, Apple
# Mail and most others). Mail apps often wrap it onto a second line.
_ATTRIBUTION_END = re.compile(r"\bwrote:\s*$")
_ORIGINAL_MESSAGE = re.compile(r"^-{2,}\s*Original Message\s*-{2,}$", re.IGNORECASE)
_OUTLOOK_HEADER = re.compile(r"^(Sent|Date):\s")


def split_quoted(text: str) -> tuple[str, str]:
    """Split a message into what the sender wrote and the earlier mail it quotes.

    Replies usually end with the whole conversation so far. In a thread view
    that repeats every earlier message, so the quoted part is folded away. This
    is a heuristic: when no quote marker is found, or the marker is at the very
    top (answers written between quoted lines), nothing is hidden.
    """
    lines = text.split("\n")
    # Lines after this one are all blank or "> " quotes. Found once, up front, so
    # the loop below stays linear however long the message is.
    last_unquoted = max(
        (i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith(">")),
        default=-1,
    )
    for i in range(len(lines)):
        if _starts_quote(lines, i, last_unquoted):
            new = "\n".join(lines[:i]).rstrip()
            if not new:
                break
            return new, "\n".join(lines[i:]).strip()
    return text, ""


def _starts_quote(lines: list[str], i: int, last_unquoted: int) -> bool:
    line = lines[i].strip()
    if line.startswith("On ") and len(line) < 300:
        if _ATTRIBUTION_END.search(line):
            return True
        following = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _ATTRIBUTION_END.search(following) and len(line) + len(following) < 300:
            return True
    if _ORIGINAL_MESSAGE.match(line):
        return True
    if (
        line.startswith("From:")
        and any(  # Outlook: From/Sent/To/Subject block
            _OUTLOOK_HEADER.match(later.strip()) for later in lines[i + 1 : i + 4]
        )
    ):
        return True
    # A block of "> " lines that runs to the end of the message.
    return line.startswith(">") and i > last_unquoted
