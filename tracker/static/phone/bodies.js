// Email bodies for the phone app: a JavaScript port of tracker/bodies.py.
// The output is always plain text; HTML is converted, never rendered.

export const MAX_BODY_CHARS = 20_000;
export const MAX_HTML_CHARS = 200_000;
export const TRUNCATED = "\n\n[… truncated]";

// --- Gmail's MIME tree -> text --------------------------------------------------------

/** The readable text of a message, from the `payload` Gmail returns with format=full. */
export function extractText(payload) {
  const plain = [];
  const html = [];
  for (const part of textParts(payload || {})) {
    const text = decodeBody(part);
    if (text === null) continue;
    ((part.mimeType || "").toLowerCase() === "text/plain" ? plain : html).push(text);
  }
  let text;
  if (plain.length) text = plain.join("\n\n");
  else if (html.length) text = html.map(htmlToText).join("\n\n");
  else return "";
  return tidy(text);
}

function* textParts(part) {
  const mime = (part.mimeType || "").toLowerCase();
  if (mime.startsWith("multipart/")) {
    for (const child of part.parts || []) yield* textParts(child);
  } else if ((mime === "text/plain" || mime === "text/html") && !isAttachment(part)) {
    yield part;
  }
}

function isAttachment(part) {
  if (part.filename) return true;
  return partHeader(part, "content-disposition").toLowerCase().startsWith("attachment");
}

function partHeader(part, name) {
  const found = (part.headers || []).find((h) => (h.name || "").toLowerCase() === name);
  return found ? found.value || "" : "";
}

/** Base64url data -> text in the part's declared charset (Gmail keeps the sender's bytes). */
function decodeBody(part) {
  const data = part.body?.data;
  if (!data) return null;
  let bytes;
  try {
    const binary = atob(data.replaceAll("-", "+").replaceAll("_", "/"));
    bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
  } catch {
    return null;
  }
  const charset = /charset\s*=\s*["']?([\w.:-]+)/i.exec(partHeader(part, "content-type"))?.[1] || "utf-8";
  try {
    return new TextDecoder(charset, { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("utf-8").decode(bytes); // unknown or mislabeled: replacement characters
  }
}

function tidy(text) {
  text = text.replace(/\r\n?/g, "\n").split("\n").map((line) => line.trimEnd()).join("\n");
  text = text.replace(/\n{3,}/g, "\n\n").trim();
  if (text.length > MAX_BODY_CHARS) text = text.slice(0, MAX_BODY_CHARS).trimEnd() + TRUNCATED;
  return text;
}

// --- HTML -> text -----------------------------------------------------------------------

const LINES = new Set(["div", "li", "tr", "pre", "hr", "section", "article", "header", "footer"]);
const PARAGRAPHS = new Set(["p", "ul", "ol", "table", "blockquote", "h1", "h2", "h3", "h4"]);
const HIDDEN = new Set(["script", "style", "head", "title", "template"]);
const TOKEN = /<!--[\s\S]*?(?:-->|$)|<(\/?)([a-zA-Z][a-zA-Z0-9]*)\b(?:[^>"']|"[^"]*"|'[^']*')*>|<![^>]*>|<\?[^>]*>|[^<]+|</g;
const ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0", rsquo: "’", lsquo: "‘",
  rdquo: "”", ldquo: "“", mdash: "—", ndash: "–", hellip: "…", bull: "•", copy: "©",
  reg: "®", trade: "™", middot: "·", eacute: "é", egrave: "è", aacute: "á", ntilde: "ñ",
};

function decodeEntities(text) {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);?/gi, (match, name) => {
    if (name[0] === "#") {
      const code = name[1].toLowerCase() === "x" ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
      return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match;
    }
    return ENTITIES[name.toLowerCase()] ?? match;
  });
}

/**
 * The visible text of an HTML email, with line breaks like a browser's: a <div>
 * ends a line, a <p> or list is set apart by a blank line, and breaks don't stack.
 * A small tokenizer rather than the browser's DOMParser, so it runs (and is
 * tested) in Node too; its output only ever becomes text, never HTML.
 */
export function htmlToText(html) {
  const chunks = [];
  let newlines = 2; // the start counts as a fresh paragraph
  let hidden = null; // inside <script> etc.: the tag that ends it

  const lineBreak = () => { chunks.push("\n"); newlines += 1; };
  const block = (tag) => {
    const wanted = PARAGRAPHS.has(tag) ? 2 : LINES.has(tag) ? 1 : 0;
    while (newlines < wanted) lineBreak();
  };
  const text = (value) => {
    if (value.startsWith(" ") && (chunks.at(-1) || "").endsWith(" ")) value = value.slice(1);
    chunks.push(value);
    if (value.trim()) newlines = 0;
  };

  for (const match of html.slice(0, MAX_HTML_CHARS).matchAll(TOKEN)) {
    const [token, closing, rawTag] = match;
    const tag = rawTag?.toLowerCase();
    if (hidden) {
      if (closing && tag === hidden) hidden = null;
      continue;
    }
    if (tag) {
      if (!closing && HIDDEN.has(tag)) hidden = tag;
      else if (!closing && tag === "br") lineBreak();
      else {
        block(tag);
        if (!closing && tag === "li") text("• ");
      }
    } else if (!token.startsWith("<!") && !token.startsWith("<?")) {
      text(decodeEntities(token).replace(/\s+/g, " ")); // \s includes no-break spaces
    }
  }
  const lines = chunks.join("").split("\n").map((line) => line.trim());
  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

// --- Quoted text ------------------------------------------------------------------------

const ATTRIBUTION_END = /\bwrote:\s*$/;
const ORIGINAL_MESSAGE = /^-{2,}\s*Original Message\s*-{2,}$/i;
const OUTLOOK_HEADER = /^(Sent|Date):\s/;

/** [what the sender wrote, the earlier mail it quotes]. See bodies.split_quoted. */
export function splitQuoted(text) {
  const lines = text.split("\n");
  let lastUnquoted = -1;
  lines.forEach((line, i) => {
    if (line.trim() && !line.trimStart().startsWith(">")) lastUnquoted = i;
  });
  for (let i = 0; i < lines.length; i++) {
    if (startsQuote(lines, i, lastUnquoted)) {
      const fresh = lines.slice(0, i).join("\n").trimEnd();
      if (!fresh) break;
      return [fresh, lines.slice(i).join("\n").trim()];
    }
  }
  return [text, ""];
}

function startsQuote(lines, i, lastUnquoted) {
  const line = lines[i].trim();
  if (line.startsWith("On ") && line.length < 300) {
    if (ATTRIBUTION_END.test(line)) return true;
    const following = (lines[i + 1] || "").trim();
    if (ATTRIBUTION_END.test(following) && line.length + following.length < 300) return true;
  }
  if (ORIGINAL_MESSAGE.test(line)) return true;
  if (line.startsWith("From:") && lines.slice(i + 1, i + 4).some((l) => OUTLOOK_HEADER.test(l.trim()))) {
    return true;
  }
  return line.startsWith(">") && i > lastUnquoted;
}
