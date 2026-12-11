"""Configuration loading: YAML files in config/ plus secrets from .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TZ_NAME = "Asia/Qatar"


class ConfigError(ValueError):
    """Raised for a missing or malformed configuration value."""


@dataclass(slots=True)
class Theme:
    id: str
    label: str
    weight: int
    keywords: list[str]


@dataclass(slots=True)
class Profile:
    summary: str
    themes: list[Theme]
    eligibility_positive: list[str]
    eligibility_negative: list[str]
    exclusions: list[str]
    saturation: int = 12

    def all_keywords(self) -> list[str]:
        return [k for t in self.themes for k in t.keywords]


@dataclass(slots=True)
class Settings:
    home: Path
    config_dir: Path
    timezone: ZoneInfo
    state_db: Path
    obsidian_grants_dir: Path
    obsidian_cfps_dir: Path
    kanban_inbox_dir: Path
    user_agent: str
    timeout_seconds: float
    min_delay_seconds: float
    max_retries: int
    respect_robots_txt: bool
    ollama_url: str
    ollama_model: str
    ollama_timeout_seconds: float
    ollama_max_input_chars: int
    closing_soon_days: int
    min_fit_score_for_telegram: int
    max_telegram_cards: int
    telegram_bot_token: str = field(default="", repr=False)
    telegram_allowed_user_id: int | None = None
    telegram_chat_id: int | None = None
    env_file: Path | None = None
    env_file_found: bool = False


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping")
    return data


def _int_or_none(raw: str | None, name: str) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a numeric Telegram id, got {raw!r}") from exc


def _resolve(home: Path, value: str) -> Path:
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else (home / p)


def load_settings(
    home: Path | None = None,
    env_file: Path | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    """Load settings.yaml, then overlay `.env` values, then real environment variables."""
    env: dict[str, str] = {}
    home = home or Path(os.environ.get("RS_HOME", str(PROJECT_ROOT)))
    env_path = env_file or Path(os.environ.get("RS_ENV_FILE", str(home / ".env")))
    found = env_path.is_file()
    if found:
        env.update({k: v for k, v in dotenv_values(env_path).items() if v is not None})
    env.update(environ if environ is not None else dict(os.environ))

    config_dir = _resolve(home, env.get("RS_CONFIG_DIR", "config"))
    raw = _load_yaml(config_dir / "settings.yaml")
    paths = raw.get("paths", {})
    http = raw.get("http", {})
    oll = raw.get("ollama", {})
    dig = raw.get("digest", {})
    tz_name = str(raw.get("timezone", TZ_NAME))
    if tz_name != TZ_NAME:
        raise ConfigError(f"timezone must be {TZ_NAME} for this deployment (got {tz_name})")

    allowed = _int_or_none(env.get("TELEGRAM_ALLOWED_USER_ID"), "TELEGRAM_ALLOWED_USER_ID")
    chat = _int_or_none(env.get("TELEGRAM_CHAT_ID"), "TELEGRAM_CHAT_ID")

    return Settings(
        home=home,
        config_dir=config_dir,
        timezone=ZoneInfo(tz_name),
        state_db=_resolve(home, env.get("RS_STATE_DB", paths.get("state_db", "state/scanners.db"))),
        obsidian_grants_dir=_resolve(
            home, env.get("RS_OBSIDIAN_GRANTS_DIR", paths["obsidian_grants_dir"])
        ),
        obsidian_cfps_dir=_resolve(
            home, env.get("RS_OBSIDIAN_CFPS_DIR", paths["obsidian_cfps_dir"])
        ),
        kanban_inbox_dir=_resolve(home, env.get("RS_KANBAN_INBOX_DIR", paths["kanban_inbox_dir"])),
        user_agent=str(http.get("user_agent", "HBKU-ResearchScanner/1.0")),
        timeout_seconds=float(http.get("timeout_seconds", 25)),
        min_delay_seconds=float(env.get("RS_MIN_DELAY_SECONDS", http.get("min_delay_seconds", 3))),
        max_retries=int(http.get("max_retries", 2)),
        respect_robots_txt=bool(http.get("respect_robots_txt", True)),
        ollama_url=str(env.get("RS_OLLAMA_URL", oll.get("url", "http://127.0.0.1:11434"))),
        ollama_model=str(env.get("RS_OLLAMA_MODEL", oll.get("model", "secondbrain-summarizer"))),
        ollama_timeout_seconds=float(oll.get("timeout_seconds", 120)),
        ollama_max_input_chars=int(oll.get("max_input_chars", 6000)),
        closing_soon_days=int(dig.get("closing_soon_days", 30)),
        min_fit_score_for_telegram=int(dig.get("min_fit_score_for_telegram", 3)),
        max_telegram_cards=int(dig.get("max_telegram_cards", 8)),
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_allowed_user_id=allowed,
        telegram_chat_id=chat if chat is not None else allowed,
        env_file=env_path,
        env_file_found=found,
    )


def load_profile(config_dir: Path) -> Profile:
    raw = _load_yaml(config_dir / "research_profile.yaml")
    themes = [
        Theme(
            id=str(t["id"]),
            label=str(t.get("label", t["id"])),
            weight=int(t.get("weight", 1)),
            keywords=[str(k).lower() for k in t.get("keywords", [])],
        )
        for t in raw.get("themes", [])
    ]
    if not themes:
        raise ConfigError("research_profile.yaml needs at least one theme")
    elig = raw.get("eligibility", {})
    return Profile(
        summary=str(raw.get("summary", "")).strip(),
        themes=themes,
        eligibility_positive=[str(x).lower() for x in elig.get("positive", [])],
        eligibility_negative=[str(x).lower() for x in elig.get("negative", [])],
        exclusions=[str(x).lower() for x in raw.get("exclusions", [])],
        saturation=int(raw.get("keyword_fallback", {}).get("saturation", 12)),
    )


def load_grant_sources(config_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw = _load_yaml(config_dir / "grant_sources.yaml")
    sources = list(raw.get("sources", []))
    _check_unique(sources, "grant_sources.yaml")
    for s in sources:
        for key in ("id", "name", "type", "url"):
            if key not in s:
                raise ConfigError(f"grant source {s.get('id', '?')} is missing {key!r}")
    return dict(raw.get("defaults", {})), sources


def load_journals(config_dir: Path) -> list[dict[str, Any]]:
    raw = _load_yaml(config_dir / "journals.yaml")
    journals = list(raw.get("journals", []))
    _check_unique(journals, "journals.yaml")
    for j in journals:
        for key in ("id", "name", "publisher", "adapter", "url"):
            if key not in j:
                raise ConfigError(f"journal {j.get('id', '?')} is missing {key!r}")
        if j["adapter"] == "apa" and not j.get("match"):
            raise ConfigError(f"APA journal {j['id']} needs a 'match' heading")
    return journals


def _check_unique(items: list[dict[str, Any]], where: str) -> None:
    seen: set[str] = set()
    for it in items:
        ident = str(it.get("id", ""))
        if not ident:
            raise ConfigError(f"{where}: every entry needs an id")
        if ident in seen:
            raise ConfigError(f"{where}: duplicate id {ident!r}")
        seen.add(ident)
