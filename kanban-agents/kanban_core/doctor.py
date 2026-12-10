"""``kanban-agent --doctor``: check configuration without changing anything."""

from __future__ import annotations

import os
import platform
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from kanban_core.config import PROMPTS_DIR, TEMPLATES_DIR, Settings
from kanban_core.llm import LLMError, OllamaClient, Transport, urllib_transport
from kanban_core.prompts import PromptError, load_prompt
from kanban_core.roles import POLICIES
from obsidian.rules import RulesFormatError, parse_rules
from obsidian.vault import VaultLayout
from telegram_bot.client import TOKEN_RE

Level = Literal["OK", "WARN", "FAIL"]
PROMPT_NAMES = (
    "gatekeeper",
    "clinical_airgap",
    "kanban_comms",
    "research_memory",
    "synthesize_rules",
)


@dataclass
class DoctorReport:
    checks: list[tuple[Level, str]] = field(default_factory=list)

    def add(self, level: Level, msg: str) -> None:
        self.checks.append((level, msg))

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _ in self.checks)

    def render(self) -> str:
        return "\n".join(f"[{level:4}] {msg}" for level, msg in self.checks)


def run_doctor(settings: Settings, *, llm_transport: Transport = urllib_transport) -> DoctorReport:
    r = DoctorReport()
    r.add("OK" if platform.system() == "Darwin" else "WARN", f"platform: {platform.system()}")

    # Vault
    if settings.vault_path is None:
        r.add("FAIL", "VAULT_PATH is not set")
    elif not settings.vault_path.is_dir():
        r.add("FAIL", "VAULT_PATH does not exist")
    else:
        layout = VaultLayout(settings.vault_path, settings.kanban_board)
        for p, label in (
            (layout.priority_rules, "System/priority-rules.md"),
            (layout.decision_log, "System/decision-log.md"),
            (layout.people / "_template.md", "People/_template.md"),
            (layout.board, settings.kanban_board),
        ):
            r.add(
                "OK" if p.exists() else "WARN",
                f"{label} {'present' if p.exists() else 'missing (run --init-vault)'}",
            )
        if layout.priority_rules.exists():
            try:
                spec = parse_rules(layout.priority_rules.read_text(encoding="utf-8"))
                r.add("OK", f"priority rules parse ({len(spec.rules)} rules)")
            except (RulesFormatError, ValueError) as exc:
                r.add("FAIL", f"priority-rules.md does not parse: {type(exc).__name__}")
        for p, label in (
            (layout.voice_profile, "voice-profile"),
            (layout.response_patterns, "response-patterns"),
        ):
            r.add(
                "OK" if p.exists() else "WARN",
                f"{label} {'imported' if p.exists() else 'not imported (run --import-v1)'}",
            )

    # State dir
    sd = settings.state_dir
    if sd.exists():
        mode = stat.S_IMODE(sd.stat().st_mode)
        r.add("OK" if mode & 0o077 == 0 else "FAIL", f"STATE_DIR permissions {oct(mode)}")
    else:
        r.add("WARN", "STATE_DIR not created yet (created on first run)")

    # Prompts & roles
    for name in PROMPT_NAMES:
        try:
            prm = load_prompt(name, PROMPTS_DIR)
            policy = {str(k): v for k, v in POLICIES.items()}[prm.role]
            role_backends = {str(b) for b in policy.backends}
            ok = set(prm.allowed_backends) == role_backends
            r.add(
                "OK" if ok else "FAIL",
                f"prompt {name} v{prm.version} "
                f"({'matches' if ok else 'MISMATCH with'} role policy)",
            )
        except (PromptError, KeyError) as exc:
            r.add("FAIL", f"prompt {name}: {exc}")
    r.add("OK" if TEMPLATES_DIR.is_dir() else "FAIL", "vault templates bundled")

    # Local model
    ollama = OllamaClient(settings.ollama_url, settings.ollama_model, transport=llm_transport)
    r.add(
        "OK" if ollama.is_loopback else "FAIL",
        "OLLAMA_URL is loopback (required for clinical airgap)",
    )
    if not settings.ollama_model:
        r.add("FAIL", "OLLAMA_MODEL is not set")
    else:
        try:
            models = ollama.list_models()
            have = any(
                m == settings.ollama_model or m.split(":")[0] == settings.ollama_model
                for m in models
            )
            r.add(
                "OK" if have else "FAIL",
                f"Ollama reachable; model {'pulled' if have else 'NOT pulled'}",
            )
        except LLMError:
            r.add("FAIL", "Ollama not reachable at OLLAMA_URL")

    # Cloud
    if settings.cloud_provider == "none":
        r.add("OK", "cloud escalation off (CLOUD_PROVIDER=none)")
    else:
        r.add(
            "OK" if settings.cloud_configured else "FAIL",
            f"cloud provider {settings.cloud_provider} key+model set",
        )
        r.add(
            "OK" if settings.allow_cloud_escalation else "WARN",
            f"ALLOW_CLOUD_ESCALATION={'1' if settings.allow_cloud_escalation else '0'}",
        )
    if settings.clinical_egress_flags:
        r.add("FAIL", "clinical egress flag(s) on: " + ", ".join(settings.clinical_egress_flags))
    else:
        r.add("OK", "no clinical egress flags set")

    # Telegram & signing
    tok = settings.telegram_work_bot_token
    r.add("OK" if TOKEN_RE.match(tok or "") else "FAIL", "TELEGRAM_WORK_BOT_TOKEN format")
    if tok and tok == settings.telegram_family_bot_token:
        r.add("FAIL", "work bot token equals family bot token")
    r.add("OK" if settings.telegram_allowed_user_id else "FAIL", "TELEGRAM_ALLOWED_USER_ID set")
    r.add(
        "OK" if len(settings.action_signing_key) >= 32 else "FAIL", "ACTION_SIGNING_KEY >= 32 chars"
    )
    r.add(
        "OK" if settings.calibration_mode else "WARN",
        f"CALIBRATION_MODE={'1' if settings.calibration_mode else '0'}; "
        f"graduation threshold {settings.graduation_threshold}",
    )

    # Adapters
    if settings.mail_draft_adapter == "macuse":
        ok = bool(
            settings.macuse_bin
            and Path(settings.macuse_bin).exists()
            and settings.macuse_mail_draft_args
        )
        r.add(
            "OK" if ok else "WARN",
            "macuse mail draft adapter configured"
            if ok
            else "macuse adapter not configured; using file drafts",
        )
    else:
        r.add("OK", "mail drafts: file stubs in STATE_DIR/drafts")
    inbox = settings.inbox_dir or settings.state_dir / "inbox"
    r.add(
        "OK" if inbox.is_dir() or settings.macuse_mail_list_args else "WARN",
        "intake: " + ("macuse mail" if settings.macuse_mail_list_args else "JSON drop folder"),
    )
    env_file = os.environ.get("KANBAN_ENV_FILE")
    if env_file and Path(env_file).exists():
        mode = stat.S_IMODE(Path(env_file).stat().st_mode)
        r.add("OK" if mode & 0o077 == 0 else "WARN", f".env permissions {oct(mode)}")
    return r
