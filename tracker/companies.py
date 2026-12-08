"""Guess a company name from an email address: jane@jobs.acme.com -> "Acme".

This is a heuristic, not a lookup. It takes the label just before the domain
suffix, so subdomains like `jobs.` or `mail.` are skipped. Addresses at
personal email providers have no company, so the domain itself is shown.
"""

from __future__ import annotations

import re

PERSONAL_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
    }
)

# Country suffixes that take two labels, like acme.co.uk. A full list exists
# (the Public Suffix List), but these cover the common cases without a download.
TWO_LABEL_SUFFIXES = frozenset(
    {
        "co.uk", "ac.uk", "org.uk", "com.au", "edu.au", "co.nz", "co.jp",
        "co.in", "co.kr", "com.br", "com.sg", "com.hk", "com.cn", "com.mx",
    }
)  # fmt: skip


def company_from_email(address: str) -> str:
    domain = address.rpartition("@")[2].strip().lower().rstrip(".")
    if not domain:
        return "Unknown"
    if domain in PERSONAL_EMAIL_DOMAINS:
        return domain

    labels = domain.split(".")
    suffix_length = 2 if ".".join(labels[-2:]) in TWO_LABEL_SUFFIXES else 1
    if len(labels) <= suffix_length:
        return domain
    return _prettify(labels[-suffix_length - 1])


def _prettify(label: str) -> str:
    """two-sigma -> "Two Sigma"; short labels like ibm are usually acronyms -> "IBM"."""
    words = [w for w in re.split(r"[-_]+", label) if w]
    if len(words) == 1 and len(words[0]) <= 3:
        return words[0].upper()
    return " ".join(w.capitalize() for w in words)
