"""macOS adapters for drafts and lookups. None of these can send anything.

The interfaces deliberately have no ``send`` method. Every adapter only *stages*
a draft (Apple Mail draft, a Messages/WhatsApp text file to paste) or reads.

``Macuse*`` classes are stubs for the macuse bridge on the Mac mini. The exact
macuse command syntax must be verified on Day 1 (see docs/DAY1-SETUP.md), so they
take an argv template from the environment instead of guessing it. Until that is
set they raise ``AdapterNotConfigured`` and the file-based adapters are used.
"""

from __future__ import annotations

import email.utils
import json
import re
import shlex
import subprocess
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from kanban_core.state import ensure_private_dir


class AdapterNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class DraftResult:
    location: str  # a file path or an app-side identifier, never content


class MailDraftAdapter(Protocol):
    def create_draft(self, to: str | None, subject: str, body: str, ref: str) -> DraftResult: ...


class MessageDraftAdapter(Protocol):
    def stage_draft(self, channel: str, recipient: str, body: str, ref: str) -> DraftResult: ...


class CalendarLookupAdapter(Protocol):
    def busy_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]: ...


_SAFE = re.compile(r"[^A-Za-z0-9_-]")


class FileMailDraftAdapter:
    """Default: writes an unsent .eml draft stub into STATE_DIR/drafts (0600).
    It carries ``X-Unsent: 1``; whether Apple Mail opens that as an editable draft is
    a Day-1 check. Either way you open it, edit it and send it yourself."""

    def __init__(self, drafts_dir: Path) -> None:
        self.drafts_dir = drafts_dir

    def create_draft(self, to: str | None, subject: str, body: str, ref: str) -> DraftResult:
        ensure_private_dir(self.drafts_dir)
        msg = EmailMessage()
        if to:
            msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["X-Unsent"] = "1"
        msg["X-Kanban-Agents-Draft"] = ref
        msg.set_content(body)
        path = self.drafts_dir / f"{_SAFE.sub('', ref)}.eml"
        path.write_bytes(bytes(msg))
        path.chmod(0o600)
        return DraftResult(str(path))


class FileMessageDraftAdapter:
    """Stages a Messages/WhatsApp reply as a text file to copy from. Never sends."""

    def __init__(self, drafts_dir: Path) -> None:
        self.drafts_dir = drafts_dir

    def stage_draft(self, channel: str, recipient: str, body: str, ref: str) -> DraftResult:
        ensure_private_dir(self.drafts_dir)
        path = self.drafts_dir / f"{_SAFE.sub('', ref)}.{_SAFE.sub('', channel)}.txt"
        path.write_text(f"To ({channel}): {recipient}\n\n{body}\n", encoding="utf-8")
        path.chmod(0o600)
        return DraftResult(str(path))


def _argv(template: str, values: dict[str, str]) -> list[str]:
    """Split a shell-style template like ``mail draft --to {to} --subject {subject}``
    and fill placeholders per argument (no shell, no injection)."""
    parts = shlex.split(template)
    return [p.format_map(values) for p in parts]


class MacuseMailDraftAdapter:
    """Stub: Apple Mail draft via macuse. Set MACUSE_BIN and MACUSE_MAIL_DRAFT_ARGS
    (for example ``mail create-draft --to {to} --subject {subject} --body-file {body_file}``)
    after checking the real macuse syntax on the Mac."""

    def __init__(self, macuse_bin: str, args_template: str, drafts_dir: Path) -> None:
        if not macuse_bin or not args_template:
            raise AdapterNotConfigured("MACUSE_BIN / MACUSE_MAIL_DRAFT_ARGS not set")
        if re.search(r"\bsend\b", args_template, re.IGNORECASE):
            raise AdapterNotConfigured("draft template must not contain a send command")
        self.bin = macuse_bin
        self.template = args_template
        self.drafts_dir = drafts_dir

    def create_draft(self, to: str | None, subject: str, body: str, ref: str) -> DraftResult:
        ensure_private_dir(self.drafts_dir)
        body_file = self.drafts_dir / f"{_SAFE.sub('', ref)}.body.txt"
        body_file.write_text(body, encoding="utf-8")
        body_file.chmod(0o600)
        argv = [
            self.bin,
            *_argv(
                self.template, {"to": to or "", "subject": subject, "body_file": str(body_file)}
            ),
        ]
        subprocess.run(argv, check=True, capture_output=True, timeout=60)
        return DraftResult(f"macuse-mail-draft:{ref}")


class MacuseCalendarLookupAdapter:
    """Stub: read-only free/busy via macuse. Set MACUSE_CALENDAR_ARGS after Day-1
    verification; expects JSON ``[{"start": iso, "end": iso}, ...]`` on stdout."""

    def __init__(self, macuse_bin: str, args_template: str) -> None:
        if not macuse_bin or not args_template:
            raise AdapterNotConfigured("MACUSE_BIN / MACUSE_CALENDAR_ARGS not set")
        self.bin = macuse_bin
        self.template = args_template

    def busy_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        argv = [
            self.bin,
            *_argv(self.template, {"start": start.isoformat(), "end": end.isoformat()}),
        ]
        out = subprocess.run(argv, check=True, capture_output=True, timeout=60, text=True).stdout
        return [
            (datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"]))
            for b in json.loads(out or "[]")
        ]


class MacuseMessageDraftAdapter:
    """Stub: stage (not send) a Messages/WhatsApp draft via macuse. Until
    MACUSE_MESSAGE_DRAFT_ARGS is verified, use FileMessageDraftAdapter."""

    def __init__(self, macuse_bin: str, args_template: str) -> None:
        if not macuse_bin or not args_template:
            raise AdapterNotConfigured("MACUSE_BIN / MACUSE_MESSAGE_DRAFT_ARGS not set")
        if re.search(r"\bsend\b", args_template, re.IGNORECASE):
            raise AdapterNotConfigured("draft template must not contain a send command")
        self.bin = macuse_bin
        self.template = args_template

    def stage_draft(self, channel: str, recipient: str, body: str, ref: str) -> DraftResult:
        argv = [
            self.bin,
            *_argv(self.template, {"channel": channel, "to": recipient, "body": body}),
        ]
        subprocess.run(argv, check=True, capture_output=True, timeout=60)
        return DraftResult(f"macuse-{channel}-draft:{ref}")
