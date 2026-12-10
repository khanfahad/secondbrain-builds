"""Settings loaded from the environment (and an optional .env file).

Nothing here has a secret default. Every token, key and address comes from the
environment; see ``.env.example`` for the full list.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator

BUNDLE_ROOT = Path(os.environ.get("KANBAN_BUNDLE_ROOT", Path(__file__).resolve().parents[1]))
PROMPTS_DIR = BUNDLE_ROOT / "prompts"
TEMPLATES_DIR = BUNDLE_ROOT / "obsidian" / "templates"

DEFAULT_APP_HOME = Path("~/Library/Application Support/KanbanAgents")
DEFAULT_V1_DIR = Path("~/Documents/AI Workflow")

TRUTHY = {"1", "true", "yes", "on"}

# Flags that, if set to a truthy value, mean "clinical items may leave this machine".
# The clinical airgap refuses to run while any of them is on.
CLINICAL_EGRESS_FLAGS = (
    "CLINICAL_ALLOW_NETWORK",
    "CLINICAL_ALLOW_CLOUD",
    "CLINICAL_AIRGAP_EGRESS",
)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in TRUTHY


def _csv(value: str | None) -> list[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Paths
    vault_path: Path | None = None
    kanban_board: str = "Kanban/Triage.md"
    state_dir: Path = Field(default_factory=lambda: (DEFAULT_APP_HOME / "state").expanduser())
    inbox_dir: Path | None = None
    v1_config_dir: Path = Field(default_factory=lambda: DEFAULT_V1_DIR.expanduser())
    zotero_export_paths: tuple[Path, ...] = ()

    # Local model (Ollama)
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    ollama_embed_model: str = ""
    ollama_timeout_s: float = 120.0

    # Cloud escalation (off unless explicitly configured)
    cloud_provider: Literal["none", "anthropic", "gemini"] = "none"
    allow_cloud_escalation: bool = False
    cloud_model: str = ""
    anthropic_api_key: str = Field(default="", repr=False)
    gemini_api_key: str = Field(default="", repr=False)

    # Calibration
    calibration_mode: bool = True
    graduation_threshold: int = 10

    # Telegram (work bot only)
    telegram_work_bot_token: str = Field(default="", repr=False)
    telegram_family_bot_token: str = Field(default="", repr=False)
    telegram_allowed_user_id: int | None = None

    # Executor
    action_signing_key: str = Field(default="", repr=False)
    action_token_ttl_s: int = 3 * 24 * 3600

    # Gatekeeper extras
    clinical_keywords: tuple[str, ...] = ()
    clinical_sender_domains: tuple[str, ...] = ()
    clinical_egress_flags: tuple[str, ...] = ()

    # macOS adapters
    macuse_bin: str = ""
    macuse_mail_draft_args: str = ""
    macuse_mail_list_args: str = ""
    macuse_calendar_args: str = ""
    macuse_message_draft_args: str = ""
    mail_draft_adapter: Literal["file", "macuse"] = "file"

    @field_validator("graduation_threshold")
    @classmethod
    def _threshold_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("GRADUATION_THRESHOLD must be >= 1")
        return v

    # ----- derived paths -----
    @property
    def board_path(self) -> Path:
        if self.vault_path is None:
            raise RuntimeError("VAULT_PATH is not set")
        return self.vault_path / self.kanban_board

    @property
    def clinical_hold_dir(self) -> Path:
        return self.state_dir / "clinical-hold"

    @property
    def cloud_configured(self) -> bool:
        if self.cloud_provider == "anthropic":
            return bool(self.anthropic_api_key and self.cloud_model)
        if self.cloud_provider == "gemini":
            return bool(self.gemini_api_key and self.cloud_model)
        return False


def load_settings(env: Mapping[str, str] | None = None, env_file: Path | None = None) -> Settings:
    """Build Settings from a mapping (default: os.environ) overlaid on an optional .env file."""
    merged: dict[str, str] = {}
    file_path = env_file or (
        Path(os.environ["KANBAN_ENV_FILE"]).expanduser()
        if "KANBAN_ENV_FILE" in os.environ
        else None
    )
    if file_path is not None and file_path.is_file():
        merged.update({k: v for k, v in dotenv_values(file_path).items() if v is not None})
    merged.update(dict(os.environ if env is None else env))

    def get(key: str) -> str | None:
        val = merged.get(key)
        return val if val not in (None, "") else None

    def path(key: str) -> Path | None:
        val = get(key)
        return Path(val).expanduser() if val else None

    uid = get("TELEGRAM_ALLOWED_USER_ID")
    kwargs: dict[str, object] = {
        "vault_path": path("VAULT_PATH"),
        "inbox_dir": path("INBOX_DIR"),
        "zotero_export_paths": tuple(
            Path(p).expanduser() for p in _csv(get("ZOTERO_EXPORT_PATHS"))
        ),
        "anthropic_api_key": get("ANTHROPIC_API_KEY") or "",
        "gemini_api_key": get("GEMINI_API_KEY") or "",
        "telegram_work_bot_token": get("TELEGRAM_WORK_BOT_TOKEN") or "",
        "telegram_family_bot_token": get("TELEGRAM_FAMILY_BOT_TOKEN") or "",
        "telegram_allowed_user_id": int(uid) if uid else None,
        "action_signing_key": get("ACTION_SIGNING_KEY") or "",
        "clinical_keywords": tuple(_csv(get("CLINICAL_KEYWORDS"))),
        "clinical_sender_domains": tuple(d.lower() for d in _csv(get("CLINICAL_SENDER_DOMAINS"))),
        "clinical_egress_flags": tuple(f for f in CLINICAL_EGRESS_FLAGS if _truthy(get(f))),
        "calibration_mode": _truthy(get("CALIBRATION_MODE") or "1"),
        "allow_cloud_escalation": _truthy(get("ALLOW_CLOUD_ESCALATION")),
    }
    simple = {
        "KANBAN_BOARD": "kanban_board",
        "OLLAMA_URL": "ollama_url",
        "OLLAMA_MODEL": "ollama_model",
        "OLLAMA_EMBED_MODEL": "ollama_embed_model",
        "OLLAMA_TIMEOUT_S": "ollama_timeout_s",
        "CLOUD_PROVIDER": "cloud_provider",
        "CLOUD_MODEL": "cloud_model",
        "GRADUATION_THRESHOLD": "graduation_threshold",
        "ACTION_TOKEN_TTL_S": "action_token_ttl_s",
        "MACUSE_BIN": "macuse_bin",
        "MACUSE_MAIL_DRAFT_ARGS": "macuse_mail_draft_args",
        "MACUSE_MAIL_LIST_ARGS": "macuse_mail_list_args",
        "MACUSE_CALENDAR_ARGS": "macuse_calendar_args",
        "MACUSE_MESSAGE_DRAFT_ARGS": "macuse_message_draft_args",
        "MAIL_DRAFT_ADAPTER": "mail_draft_adapter",
    }
    for env_key, field in simple.items():
        val = get(env_key)
        if val is not None:
            kwargs[field] = val
    for env_key, field in {"STATE_DIR": "state_dir", "V1_CONFIG_DIR": "v1_config_dir"}.items():
        p = path(env_key)
        if p is not None:
            kwargs[field] = p
    return Settings.model_validate(kwargs)
