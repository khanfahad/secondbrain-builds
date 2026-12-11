"""research-scanner: unified CLI.

research-scanner --doctor                 check .env, Ollama, SQLite, every source URL
research-scanner --dry-run grants         scan, print the digest, write/send nothing
research-scanner grants [--topic "..."]   grant finder (Obsidian digest + Telegram cards)
research-scanner cfps                     monthly journal CFP scan
research-scanner serve-bot                Telegram Work Bot (long polling)
research-scanner status                   source health from SQLite
"""

from __future__ import annotations

import argparse
import logging
import platform
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

from core.config import (
    ConfigError,
    Settings,
    load_grant_sources,
    load_journals,
    load_profile,
    load_settings,
)
from core.dates import DOHA, now_utc
from core.http import PoliteFetcher
from core.models import Kind, RunResult, SourceResult
from core.scoring import KeywordScorer, OllamaScorer, RelevanceScorer
from core.state import StateDB
from outputs.obsidian import render_digest, write_digest
from outputs.telegram import BotContext, TelegramClient, TelegramError, WorkBot, send_digest
from scanners.cfps import run_cfps
from scanners.grants import run_grants

log = logging.getLogger("research_scanner")


@dataclass(slots=True)
class Deps:
    """Injection points so tests can run the whole CLI offline."""

    http_transport: httpx.BaseTransport | None = None
    ollama_transport: httpx.BaseTransport | None = None
    telegram_transport: httpx.BaseTransport | None = None
    clock: Callable[[], datetime] = now_utc
    sleep: Callable[[float], None] | None = None
    out: list[str] = field(default_factory=list)

    def print(self, text: str) -> None:
        self.out.append(text)
        print(text)


def _fetcher(settings: Settings, deps: Deps) -> PoliteFetcher:
    kwargs = {}
    if deps.sleep is not None:
        kwargs["sleep"] = deps.sleep
    return PoliteFetcher(
        settings.user_agent,
        timeout=settings.timeout_seconds,
        min_delay=settings.min_delay_seconds,
        max_retries=settings.max_retries,
        respect_robots=settings.respect_robots_txt,
        transport=deps.http_transport,
        **kwargs,  # type: ignore[arg-type]
    )


def _scorer(settings: Settings, deps: Deps, offline_llm: bool) -> RelevanceScorer:
    profile = load_profile(settings.config_dir)
    ollama = None
    if not offline_llm:
        ollama = OllamaScorer(
            settings.ollama_url,
            settings.ollama_model,
            profile,
            timeout=settings.ollama_timeout_seconds,
            max_input_chars=settings.ollama_max_input_chars,
            transport=deps.ollama_transport,
        )
    return RelevanceScorer(KeywordScorer(profile), ollama)


def _telegram(settings: Settings, deps: Deps) -> TelegramClient | None:
    if not settings.telegram_bot_token or settings.telegram_chat_id is None:
        return None
    return TelegramClient(settings.telegram_bot_token, transport=deps.telegram_transport)


# ------------------------------------------------------------------ scans
def do_scan(
    kind: Kind,
    settings: Settings,
    deps: Deps,
    *,
    topic: str | None = None,
    dry_run: bool = False,
    include_seen: bool = False,
    no_telegram: bool = False,
    offline_llm: bool = False,
    only: list[str] | None = None,
) -> tuple[RunResult, Path | None]:
    now = deps.clock()
    profile = load_profile(settings.config_dir)
    db = StateDB(settings.state_db)
    scorer = _scorer(settings, deps, offline_llm)
    log.info("scoring mode: %s", scorer.mode)
    try:
        with _fetcher(settings, deps) as fetcher:
            if kind is Kind.GRANT:
                result = run_grants(
                    settings,
                    profile,
                    fetcher,
                    scorer,
                    db,
                    now,
                    topic=topic,
                    include_seen=include_seen,
                    dry_run=dry_run,
                    only=only,
                )
            else:
                result = run_cfps(
                    settings,
                    profile,
                    fetcher,
                    scorer,
                    db,
                    now,
                    include_seen=include_seen,
                    dry_run=dry_run,
                    only=only,
                )
        if dry_run:
            deps.print(render_digest(result, now, scorer.mode, topic))
            return result, None
        out_dir = settings.obsidian_grants_dir if kind is Kind.GRANT else settings.obsidian_cfps_dir
        path = write_digest(result, out_dir, now, scorer.mode, topic)
        db.record_run(
            kind, result.run_at_utc, len(result.items), len(result.unhealthy_sources), str(path)
        )
        deps.print(
            f"Wrote {path} ({len(result.items)} items, "
            f"{len(result.unhealthy_sources)} sources needing check)"
        )
        if not no_telegram:
            client = _telegram(settings, deps)
            if client is None:
                log.warning("Telegram not configured; skipped alerts")
            else:
                assert settings.telegram_chat_id is not None
                try:
                    send_digest(
                        client,
                        settings.telegram_chat_id,
                        result,
                        now,
                        path,
                        settings.min_fit_score_for_telegram,
                        settings.max_telegram_cards,
                        topic,
                    )
                except TelegramError as exc:
                    log.error("Telegram alert failed: %s", exc)
                finally:
                    client.close()
        return result, path
    finally:
        scorer.close()
        db.close()


# ------------------------------------------------------------------ doctor
@dataclass(slots=True)
class Doctor:
    deps: Deps
    fails: int = 0
    warns: int = 0

    def ok(self, msg: str) -> None:
        self.deps.print(f"[ OK ] {msg}")

    def warn(self, msg: str) -> None:
        self.warns += 1
        self.deps.print(f"[WARN] {msg}")

    def fail(self, msg: str) -> None:
        self.fails += 1
        self.deps.print(f"[FAIL] {msg}")


def run_doctor(settings: Settings, deps: Deps, offline: bool = False) -> int:
    d = Doctor(deps)
    deps.print(f"research-scanner doctor ({datetime.now(DOHA):%Y-%m-%d %H:%M} Asia/Qatar)")
    major, minor, _ = (int(x) if x.isdigit() else 0 for x in platform.python_version_tuple())
    if (major, minor) >= (3, 12):
        d.ok(f"Python {platform.python_version()}")
    else:
        d.fail(f"Python 3.12+ required, found {platform.python_version()}")

    # .env / secrets (values are never printed)
    if settings.env_file_found:
        d.ok(f".env found at {settings.env_file}")
    else:
        d.warn(f".env not found at {settings.env_file} (copy .env.example to .env)")
    token = settings.telegram_bot_token
    if token and ":" in token:
        d.ok("TELEGRAM_BOT_TOKEN is set")
    else:
        d.fail("TELEGRAM_BOT_TOKEN missing or malformed in .env")
    if settings.telegram_allowed_user_id is not None:
        d.ok("TELEGRAM_ALLOWED_USER_ID is set (numeric)")
    else:
        d.fail("TELEGRAM_ALLOWED_USER_ID missing in .env (the bot refuses to start without it)")

    # config
    journals: list[dict[str, object]] = []
    sources: list[dict[str, object]] = []
    try:
        load_profile(settings.config_dir)
        _, sources = load_grant_sources(settings.config_dir)
        journals = load_journals(settings.config_dir)
        enabled = [s for s in sources if s.get("enabled", True)]
        d.ok(f"config OK: {len(enabled)} enabled grant sources, {len(journals)} journals")
        if len(journals) != 20:
            d.warn(f"journals.yaml lists {len(journals)} journals (expected 20)")
    except ConfigError as exc:
        d.fail(f"config error: {exc}")

    # local time zone (launchd calendar times use the Mac's local zone)
    local_off = datetime.now().astimezone().utcoffset()
    doha_off = datetime.now(DOHA).utcoffset()
    if local_off == doha_off:
        d.ok("system clock offset matches Asia/Qatar (launchd 09:00 = Doha 09:00)")
    else:
        d.warn(
            "system time zone is not Asia/Qatar: launchd runs at local 09:00; set the Mac to Doha"
        )

    # SQLite
    try:
        db = StateDB(settings.state_db)
        res = db.conn.execute("PRAGMA integrity_check").fetchone()[0]
        db.close()
        if res == "ok":
            d.ok(f"SQLite OK at {settings.state_db}")
        else:
            d.fail(f"SQLite integrity_check: {res}")
    except (sqlite3.Error, OSError) as exc:
        d.fail(f"SQLite error at {settings.state_db}: {exc}")

    # output folders
    for label, path in (
        ("Obsidian grants folder", settings.obsidian_grants_dir),
        ("Obsidian CFPs folder", settings.obsidian_cfps_dir),
        ("Kanban inbox", settings.kanban_inbox_dir),
    ):
        _check_writable(d, label, path)

    # Ollama
    profile_ok = True
    try:
        profile = load_profile(settings.config_dir)
    except ConfigError:
        profile_ok = False
    if offline or not profile_ok:
        d.warn("Ollama check skipped")
    else:
        oll = OllamaScorer(
            settings.ollama_url, settings.ollama_model, profile, transport=deps.ollama_transport
        )
        if oll.available():
            d.ok(f"Ollama reachable with model {settings.ollama_model}")
        else:
            d.warn(
                f"Ollama not reachable or model {settings.ollama_model!r} missing: "
                "scans will use the keyword fallback"
            )
        oll.close()

    # Telegram
    if offline or not (token and ":" in token):
        d.warn("Telegram getMe skipped")
    else:
        client = TelegramClient(token, transport=deps.telegram_transport)
        try:
            me = client.call("getMe")
            d.ok(f"Telegram bot reachable (@{me.get('username', '?')})")
        except TelegramError as exc:
            d.fail(f"Telegram: {exc}")
        finally:
            client.close()

    # live sources
    if offline:
        d.warn("live source checks skipped (--offline)")
    else:
        _check_sources(d, settings, deps, sources, journals)

    deps.print(f"\nDoctor finished: {d.fails} failure(s), {d.warns} warning(s).")
    return 1 if d.fails else 0


def _check_writable(d: Doctor, label: str, path: Path) -> None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        with tempfile.NamedTemporaryFile(dir=probe, prefix=".rs-doctor-", delete=True):
            pass
    except OSError as exc:
        d.fail(
            f"{label}: cannot write under {probe} ({exc.strerror}); grant Files & Folders access"
        )
        return
    if path.exists():
        d.ok(f"{label} writable: {path}")
    else:
        d.warn(f"{label} will be created on first run: {path}")


def _check_sources(
    d: Doctor,
    settings: Settings,
    deps: Deps,
    sources: list[dict[str, object]],
    journals: list[dict[str, object]],
) -> None:
    db = StateDB(settings.state_db)
    now_iso = deps.clock().replace(microsecond=0).isoformat()
    checked: dict[str, tuple[bool, str]] = {}
    with _fetcher(settings, deps) as fetcher:
        entries: list[tuple[Kind, dict[str, object]]] = [(Kind.GRANT, s) for s in sources]
        entries += [(Kind.CFP, j) for j in journals]
        for kind, e in entries:
            name = f"{kind.value}:{e['id']}"
            url = str(e["url"])
            if not e.get("enabled", True):
                d.warn(f"{name} disabled (template or unverified): {url}")
                continue
            if url not in checked:
                if e.get("type") == "grants_gov_api":
                    res = fetcher.post_json(
                        url, {"keyword": "psychology", "rows": 1, "oppStatuses": "posted"}
                    )
                else:
                    res = fetcher.get(url)
                checked[url] = (res.ok, res.error or f"HTTP {res.status}")
                db.record_source(
                    kind,
                    SourceResult(str(e["id"]), str(e["name"]), url, res.ok, res.status, res.error),
                    now_iso,
                )
            ok, info = checked[url]
            if ok:
                d.ok(f"{name} reachable: {url}")
            else:
                d.warn(f"{name} NEEDS CHECK ({info}): {url}")
    db.close()


def status_text(settings: Settings) -> str:
    db = StateDB(settings.state_db)
    rows = db.health()
    db.close()
    if not rows:
        return "No source checks recorded yet. Run a scan or --doctor."
    bad = [r for r in rows if r.consecutive_failures > 0]
    lines = [f"{len(rows)} sources tracked, {len(bad)} needing check."]
    for r in bad[:20]:
        lines.append(f"- {r.name}: {r.last_error or 'failed'} (x{r.consecutive_failures})")
    return "\n".join(lines)


# -------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="research-scanner",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--doctor", action="store_true", help="run health checks and exit")
    p.add_argument("--offline", action="store_true", help="with --doctor: skip network checks")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="scan and print the digest; write no files, state or Telegram messages",
    )
    p.add_argument("--no-llm", action="store_true", help="skip Ollama, use keyword scoring")
    p.add_argument("--home", type=Path, default=None, help="bundle folder (default: this folder)")
    p.add_argument("--env", type=Path, default=None, help="path to .env")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command")
    g = sub.add_parser("grants", help="run the grant finder")
    g.add_argument("--topic", default=None)
    g.add_argument("--include-seen", action="store_true")
    g.add_argument("--no-telegram", action="store_true")
    g.add_argument("--source", action="append", default=None, help="only this source id")
    c = sub.add_parser("cfps", help="run the journal CFP scan")
    c.add_argument("--include-seen", action="store_true")
    c.add_argument("--no-telegram", action="store_true")
    c.add_argument("--journal", action="append", default=None, help="only this journal id")
    sub.add_parser("serve-bot", help="run the Telegram Work Bot")
    sub.add_parser("status", help="show source health")
    dr = sub.add_parser("doctor", help="same as --doctor")
    dr.add_argument(
        "--offline", action="store_true", default=argparse.SUPPRESS, help="skip network checks"
    )
    return p


def main(argv: list[str] | None = None, deps: Deps | None = None) -> int:
    deps = deps or Deps()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = load_settings(home=args.home, env_file=args.env)
    except (ConfigError, KeyError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.doctor or args.command == "doctor":
        return run_doctor(settings, deps, offline=args.offline)
    if args.command is None:
        build_parser().print_help()
        return 2
    try:
        if args.command == "grants":
            do_scan(
                Kind.GRANT,
                settings,
                deps,
                topic=args.topic,
                dry_run=args.dry_run,
                include_seen=args.include_seen,
                no_telegram=args.no_telegram,
                offline_llm=args.no_llm,
                only=args.source,
            )
            return 0
        if args.command == "cfps":
            do_scan(
                Kind.CFP,
                settings,
                deps,
                dry_run=args.dry_run,
                include_seen=args.include_seen,
                no_telegram=args.no_telegram,
                offline_llm=args.no_llm,
                only=args.journal,
            )
            return 0
        if args.command == "status":
            deps.print(status_text(settings))
            return 0
        if args.command == "serve-bot":
            return serve_bot(settings, deps, offline_llm=args.no_llm)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    return 2


def make_bot(settings: Settings, deps: Deps, offline_llm: bool = False) -> WorkBot:
    if settings.telegram_allowed_user_id is None:
        raise ConfigError("TELEGRAM_ALLOWED_USER_ID must be set before the bot can run")
    if not settings.telegram_bot_token:
        raise ConfigError("TELEGRAM_BOT_TOKEN must be set before the bot can run")
    client = TelegramClient(settings.telegram_bot_token, transport=deps.telegram_transport)

    def _grants(topic: str | None) -> str:
        res, _ = do_scan(Kind.GRANT, settings, deps, topic=topic, offline_llm=offline_llm)
        return f"{len(res.items)} items"

    def _cfps() -> str:
        res, _ = do_scan(Kind.CFP, settings, deps, offline_llm=offline_llm)
        return f"{len(res.items)} items"

    db = StateDB(settings.state_db)
    ctx = BotContext(
        allowed_user_id=settings.telegram_allowed_user_id,
        db=db,
        kanban_dir=settings.kanban_inbox_dir,
        bookmarks_file=settings.obsidian_grants_dir.parent / "Bookmarks.md",
        run_grants=_grants,
        run_cfps=_cfps,
        status_text=lambda: status_text(settings),
        clock=deps.clock,
    )
    return WorkBot(client, ctx)


def serve_bot(settings: Settings, deps: Deps, offline_llm: bool = False) -> int:
    bot = make_bot(settings, deps, offline_llm)
    log.warning("Work Bot polling started (allowlisted user only)")
    try:
        bot.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bot.client.close()
        bot.ctx.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
