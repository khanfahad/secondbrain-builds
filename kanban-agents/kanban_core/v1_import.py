"""Import V1 config files into the vault's ``System/`` folder without touching originals.

Source files (all optional, each validated):
    voice-profile.md      -> System/voice-profile.md
    response-patterns.md  -> System/response-patterns.md
    triage-rules.md       -> System/v1/triage-rules.md   (legacy guidance for the comms prompt)
    CLAUDE.md             -> System/v1/CLAUDE.md          (reference only)

Originals are opened read-only and never modified, moved or re-timestamped. Each
imported copy gets a frontmatter header recording the source file name and SHA-256.
Existing imports are not overwritten unless ``force=True``; otherwise a ``.new``
copy is written next to them for you to compare.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from kanban_core.models import utcnow
from kanban_core.phi import PHIScanner
from obsidian.atomic import atomic_write_text, read_exact
from obsidian.vault import VaultLayout

V1_FILES: dict[str, str] = {
    "voice-profile.md": "voice-profile.md",
    "response-patterns.md": "response-patterns.md",
    "triage-rules.md": "v1/triage-rules.md",
    "CLAUDE.md": "v1/CLAUDE.md",
}
MAX_BYTES = 512 * 1024


@dataclass
class FileReport:
    name: str
    status: str  # imported | unchanged | wrote_new | missing | invalid | would_import
    detail: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class ImportReport:
    source_dir: Path
    files: list[FileReport] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(f.status == "invalid" for f in self.files)

    def render(self) -> str:
        lines = [f"V1 import from: {self.source_dir}"]
        for f in self.files:
            extra = f" ({f.detail})" if f.detail else ""
            lines.append(f"  [{f.status}] {f.name}{extra}")
            lines.extend(f"      warning: {w}" for w in f.warnings)
        return "\n".join(lines)


def validate_markdown(name: str, data: bytes) -> tuple[str | None, list[str]]:
    """Return (text, warnings) or (None, [error])."""
    if not data.strip():
        return None, ["file is empty"]
    if len(data) > MAX_BYTES:
        return None, [f"file is larger than {MAX_BYTES // 1024} KB"]
    if b"\x00" in data:
        return None, ["file looks binary"]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, ["file is not UTF-8 text"]
    warnings = []
    if not any(line.lstrip().startswith("#") for line in text.splitlines()):
        warnings.append("no Markdown headings found; imported as-is")
    return text, warnings


def _header(name: str, digest: str) -> str:
    return (
        "---\n"
        "type: v1-import\n"
        f"source_file: {name}\n"
        f"source_sha256: {digest}\n"
        f"imported_at: {utcnow().isoformat()}\n"
        "---\n\n"
    )


def _strip_header(text: str) -> str:
    if text.startswith("---\ntype: v1-import\n"):
        parts = text.split("---\n", 2)
        if len(parts) == 3:
            body = parts[2]
            return body[1:] if body.startswith("\n") else body
    return text


def import_v1(
    source_dir: Path,
    layout: VaultLayout,
    *,
    force: bool = False,
    dry_run: bool = False,
    scanner: PHIScanner | None = None,
) -> ImportReport:
    report = ImportReport(source_dir)
    if not source_dir.is_dir():
        report.files.append(FileReport(str(source_dir), "invalid", "source folder not found"))
        return report
    for name, rel in V1_FILES.items():
        src = source_dir / name
        if not src.is_file():
            report.files.append(FileReport(name, "missing", "not in source folder (skipped)"))
            continue
        with src.open("rb") as fh:  # read-only; the original is never written
            data = fh.read()
        text, notes = validate_markdown(name, data)
        if text is None:
            report.files.append(FileReport(name, "invalid", "; ".join(notes)))
            continue
        fr = FileReport(name, "imported", f"-> System/{rel}", warnings=notes)
        if scanner is not None and scanner.scan_text(text):
            fr.warnings.append(
                "contains clinical/PHI trigger words; it will be read by local and possibly "
                "cloud prompts, so make sure it holds no patient details"
            )
        digest = hashlib.sha256(data).hexdigest()
        dest = layout.system / rel
        content = _header(name, digest) + text
        if dest.exists():
            current = read_exact(dest)
            if _strip_header(current) == text:
                fr.status, fr.detail = "unchanged", f"System/{rel} already up to date"
                report.files.append(fr)
                continue
            if not force:
                fr.status, fr.detail = "wrote_new", f"System/{rel}.new (existing copy kept)"
                dest = dest.with_name(dest.name + ".new")
        if dry_run:
            fr.status = "would_import"
        else:
            atomic_write_text(dest, content)
        report.files.append(fr)
    return report
