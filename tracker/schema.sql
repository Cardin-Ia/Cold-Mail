-- One row per cold email: a message you sent that started a new conversation.
-- Timestamps are ISO-8601 text in UTC (e.g. 2026-12-08T17:04:00Z). SQLite has no
-- date type, and strings in this format sort in time order.

CREATE TABLE IF NOT EXISTS emails (
    id                INTEGER PRIMARY KEY,
    gmail_message_id  TEXT NOT NULL UNIQUE,  -- re-running sync can't create duplicates
    gmail_thread_id   TEXT NOT NULL,         -- replies and bounces arrive in this thread
    company           TEXT NOT NULL,         -- guessed from the email domain
    contact_name      TEXT,                  -- display name from the To header, if any
    contact_email     TEXT NOT NULL,
    subject           TEXT NOT NULL DEFAULT '',
    sent_at           TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'no_reply'
                      CHECK (status IN ('no_reply', 'replied', 'bounced')),
    status_changed_at TEXT,                  -- when the reply or bounce arrived
    -- A status other than no_reply always says when it happened.
    CHECK ((status = 'no_reply') = (status_changed_at IS NULL))
);

-- The table view filters by status and sorts by date.
CREATE INDEX IF NOT EXISTS idx_emails_status_sent ON emails (status, sent_at);
-- Sync looks emails up by thread when new mail arrives.
CREATE INDEX IF NOT EXISTS idx_emails_thread ON emails (gmail_thread_id);

-- The conversation each cold email started, for its detail view: the email you
-- sent, then replies, your follow-ups, auto-replies and bounce notices. Bodies
-- are plain text (HTML is converted during sync).
-- The key includes email_id because Gmail can put two of your cold emails in one
-- thread, and a bounce notice without reply headers is shown under both.
CREATE TABLE IF NOT EXISTS messages (
    email_id          INTEGER NOT NULL REFERENCES emails (id) ON DELETE CASCADE,
    gmail_message_id  TEXT NOT NULL,
    kind              TEXT NOT NULL
                      CHECK (kind IN ('sent', 'follow_up', 'reply', 'auto_reply', 'bounce')),
    sender            TEXT NOT NULL DEFAULT '',  -- From header
    recipients        TEXT NOT NULL DEFAULT '',  -- To header
    sent_at           TEXT NOT NULL,
    body              TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (email_id, gmail_message_id)
);

-- Small key/value store for sync bookkeeping, e.g. when the last sync ran.
CREATE TABLE IF NOT EXISTS sync_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
