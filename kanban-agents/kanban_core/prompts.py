"""Versioned Markdown prompts in ``prompts/``. Tune the text there, not in Python."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from kanban_core.config import PROMPTS_DIR

_VAR = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


class PromptError(ValueError):
    pass


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    role: str
    allowed_backends: tuple[str, ...]
    system: str
    user_template: str

    @property
    def variables(self) -> set[str]:
        return set(_VAR.findall(self.system)) | set(_VAR.findall(self.user_template))

    def render(self, **values: str) -> tuple[str, str]:
        """Return ``(system, user)`` with every ``{{var}}`` filled in."""
        missing = self.variables - values.keys()
        if missing:
            raise PromptError(f"prompt {self.name} missing variables: {sorted(missing)}")

        def fill(text: str) -> str:
            return _VAR.sub(lambda m: values[m.group(1)], text)

        return fill(self.system), fill(self.user_template)


def parse_prompt(name: str, text: str) -> Prompt:
    if not text.startswith("---\n"):
        raise PromptError(f"prompt {name}: missing YAML frontmatter")
    _, fm, rest = text.split("---\n", 2)
    meta = yaml.safe_load(fm) or {}
    for key in ("id", "version", "role", "allowed_backends"):
        if key not in meta:
            raise PromptError(f"prompt {name}: frontmatter missing {key!r}")
    if "## System" not in rest or "## User" not in rest:
        raise PromptError(f"prompt {name}: needs '## System' and '## User' sections")
    system = rest.split("## System", 1)[1].split("## User", 1)[0].strip()
    user = rest.split("## User", 1)[1].strip()
    return Prompt(
        name=str(meta["id"]),
        version=str(meta["version"]),
        role=str(meta["role"]),
        allowed_backends=tuple(str(b) for b in meta["allowed_backends"]),
        system=system,
        user_template=user,
    )


def load_prompt(name: str, prompts_dir: Path = PROMPTS_DIR) -> Prompt:
    path = prompts_dir / f"{name}.md"
    if not path.is_file():
        raise PromptError(f"prompt file not found: {path.name}")
    return parse_prompt(name, path.read_text(encoding="utf-8"))
