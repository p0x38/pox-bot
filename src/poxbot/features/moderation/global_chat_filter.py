from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

import discord

from .normalization import normalize_domain


class FilterAction(StrEnum):
    ALLOW = "allow"
    REVIEW = "review"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class ModerationFinding:
    code: str
    action: FilterAction
    count: int = 1


@dataclass(frozen=True, slots=True)
class ModerationResult:
    action: FilterAction
    reason_codes: tuple[str, ...]
    findings: tuple[ModerationFinding, ...]
    message_fingerprint: str | None


_URL_PATTERN = re.compile(
    r"(?i)(?:https?://|www\.)[^\s<>{}\[\]]+"
)

_IPV4_PATTERN = re.compile(
    r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"
)

_IPV6_PATTERN = re.compile(
    r"(?<![\w:])"
    r"(?=[0-9a-f:]*:[0-9a-f:]*:)"
    r"[0-9a-f:]{2,39}"
    r"(?![\w:])",
    re.IGNORECASE,
)

_EMAIL_PATTERN = re.compile(
    r"(?<![\w.+-])"
    r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
    r"(?![\w.-])",
    re.IGNORECASE,
)

_PHONE_PATTERN = re.compile(
    r"(?<!\w)"
    r"(?:\+\d{1,3}[\s.\-ー－‐−–—]?)?"  # ruff: ignore[ambiguous-unicode-character-string]
    r"(?:\(?\d{2,4}\)?[\s.\-ー－‐−–—])"  # ruff: ignore[ambiguous-unicode-character-string]
    r"\d{2,4}[\s.\-ー－‐−–—]\d{3,4}"  # ruff: ignore[ambiguous-unicode-character-string]
    r"(?!\w)"
)

_COORDINATE_PATTERN = re.compile(
    r"(?<![\d.])"
    r"(-?\d{1,3}\.\d{3,})"
    r"\s*,\s*"
    r"(-?\d{1,3}\.\d{3,})"
    r"(?![\d.])"
)


def normalize_for_matching(value: str) -> str:
    """Normalize text for detection without changing the displayed message."""
    normalized = unicodedata.normalize("NFKC", value).casefold()

    normalized = "".join(
        character
        for character in normalized
        if unicodedata.category(character) != "Cf"
    )

    return " ".join(normalized.split())


def _normalize_domain(value: str) -> str:
    value = value.strip().casefold().removeprefix("*.")

    try:
        return normalize_domain(value)
    except ValueError:
        return ""


def _compile_terms(terms: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    patterns: list[re.Pattern[str]] = []

    for term in dict.fromkeys(terms):
        normalized = normalize_for_matching(term)

        if not normalized:
            continue

        patterns.append(
            re.compile(
                rf"(?<!\w){re.escape(normalized)}(?!\w)",
            ),
        )

    return tuple(patterns)


def _find_valid_ips(content: str) -> set[str]:
    addresses: set[str] = set()

    candidates = (
        *_IPV4_PATTERN.findall(content),
        *_IPV6_PATTERN.findall(content),
    )

    for candidate in candidates:
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            continue

        addresses.add(address.compressed)

    return addresses


def _find_blocked_domains(
    content: str,
    blocked_domains: frozenset[str],
) -> set[str]:
    found: set[str] = set()

    if not blocked_domains:
        return found

    for match in _URL_PATTERN.finditer(content):
        candidate = match.group().rstrip(",.!?;:)]}>\"'")

        if candidate.startswith("www."):
            candidate = f"https://{candidate}"

        try:
            hostname = urlsplit(candidate).hostname
        except ValueError:
            continue

        if not hostname:
            continue

        hostname = _normalize_domain(hostname)

        if any(
            hostname == blocked
            or hostname.endswith(f".{blocked}")
            for blocked in blocked_domains
        ):
            found.add(hostname)

    return found


def _find_coordinates(content: str) -> int:
    count = 0

    for match in _COORDINATE_PATTERN.finditer(content):
        try:
            latitude = float(match.group(1))
            longitude = float(match.group(2))
        except ValueError:
            continue

        if -90 <= latitude <= 90 and -180 <= longitude <= 180:
            count += 1

    return count


class GlobalChatContentFilter:
    """Synchronous content inspection for Global Chat messages."""

    def __init__(
        self,
        *,
        fingerprint_key: bytes | None = None,
        blocked_terms: Iterable[str] = (),
        blocked_domains: Iterable[str] = (),
        blocked_patterns: Iterable[re.Pattern[str]] = (),
    ) -> None:
        if fingerprint_key is not None and len(fingerprint_key) < 32:
            raise ValueError("Fingerprint key must be at least 32 bytes")

        self._fingerprint_key = fingerprint_key
        self._blocked_terms = _compile_terms(blocked_terms)
        self._blocked_patterns = tuple(blocked_patterns)

        normalized_domains: set[str] = set()
        for value in blocked_domains:
            domain = _normalize_domain(value)
            if not domain:
                raise ValueError(f"Invalid blocked domain: {value!r}")
            normalized_domains.add(domain)
        self._blocked_domains = frozenset(normalized_domains)

    def _fingerprint(self, content: str) -> str | None:
        if self._fingerprint_key is None:
            return None

        return hmac.new(
            self._fingerprint_key,
            content.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def inspect(self, content: str) -> ModerationResult:
        normalized = normalize_for_matching(content)

        findings: list[ModerationFinding] = []

        def add(
            code: str,
            action: FilterAction,
            count: int = 1,
        ) -> None:
            if count > 0:
                findings.append(
                    ModerationFinding(
                        code=code,
                        action=action,
                        count=count,
                    ),
                )

        blocked_term_count = sum(
            sum(1 for _ in pattern.finditer(normalized))
            for pattern in (*self._blocked_terms, *self._blocked_patterns)
        )

        add(
            "blocked_term",
            FilterAction.BLOCK,
            blocked_term_count,
        )

        add(
            "ip_address",
            FilterAction.BLOCK,
            len(_find_valid_ips(normalized)),
        )

        add(
            "email_address",
            FilterAction.BLOCK,
            len(_EMAIL_PATTERN.findall(normalized)),
        )

        add(
            "blocked_domain",
            FilterAction.BLOCK,
            len(
                _find_blocked_domains(
                    normalized,
                    self._blocked_domains,
                ),
            ),
        )

        add(
            "possible_phone_number",
            FilterAction.REVIEW,
            sum(
                1
                for match in _PHONE_PATTERN.findall(normalized)
                if 9 <= len(re.sub(r"\D", "", match)) <= 15
            ),
        )

        add(
            "possible_coordinates",
            FilterAction.REVIEW,
            _find_coordinates(normalized),
        )

        if any(
            finding.action is FilterAction.BLOCK
            for finding in findings
        ):
            action = FilterAction.BLOCK
        elif findings:
            action = FilterAction.REVIEW
        else:
            action = FilterAction.ALLOW

        reason_codes = tuple(
            dict.fromkeys(finding.code for finding in findings)
        )

        fingerprint = self._fingerprint(normalized)

        return ModerationResult(
            action=action,
            reason_codes=reason_codes,
            findings=tuple(findings),
            message_fingerprint=fingerprint,
        )


def extract_message_text(message: discord.Message) -> str:
    """Extract text-bearing content from a Discord message."""
    parts: list[str] = []

    if message.content:
        parts.append(message.content)

    for embed in message.embeds:
        author_name = getattr(getattr(embed, "author", None), "name", None)
        footer_text = getattr(getattr(embed, "footer", None), "text", None)
        parts.extend(
            value
            for value in (
                embed.title,
                embed.description,
                embed.url,
                author_name,
                footer_text,
            )
            if isinstance(value, str) and value
        )

        for field in embed.fields:
            if field.name:
                parts.append(field.name)

            if field.value:
                parts.append(field.value)

    for attachment in message.attachments:
        if attachment.filename:
            parts.append(attachment.filename)

        if attachment.description:
            parts.append(attachment.description)

    parts.extend(sticker.name for sticker in message.stickers if sticker.name)

    poll = getattr(message, "poll", None)
    question = getattr(getattr(poll, "question", None), "text", None)
    if isinstance(question, str) and question:
        parts.append(question)

    for answer in getattr(poll, "answers", ()) or ():
        answer_text = getattr(answer, "text", None)
        if isinstance(answer_text, str) and answer_text:
            parts.append(answer_text)

    return "\n".join(parts)
