"""Wiring: build every component from Settings. Tests pass fakes through ``Overrides``."""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from agents.clinical_airgap import ClinicalAirgap
from agents.gatekeeper import Gatekeeper
from agents.kanban_comms import KanbanComms
from agents.research_memory import ResearchMemory
from calibration.engine import CalibrationEngine
from executor.macuse_adapters import (
    AdapterNotConfigured,
    FileMailDraftAdapter,
    MacuseMailDraftAdapter,
    MailDraftAdapter,
)
from executor.runner import Executor
from kanban_core.config import Settings
from kanban_core.intake import IntakeSource, JsonDropSource, MacuseMailSource
from kanban_core.llm import (
    AnthropicClient,
    GeminiClient,
    LLMBackend,
    OllamaClient,
    Transport,
    urllib_transport,
)
from kanban_core.phi import PHIScanner
from kanban_core.pipeline import Pipeline
from kanban_core.router import EscalationRouter
from kanban_core.state import StateStore
from obsidian.decision_log import DecisionLog
from obsidian.kanban import KanbanStore
from obsidian.rules import RulesStore
from obsidian.vault import VaultLayout
from telegram_bot.bot import WorkBot, check_bot_separation
from telegram_bot.callbacks import CallbackCodec
from telegram_bot.client import TelegramClient, TelegramTransport, urllib_telegram_transport
from telegram_bot.notifier import Notifier
from telegram_bot.render import OutboundGuard


@dataclass
class Overrides:
    local_llm: LLMBackend | None = None
    cloud_llm: LLMBackend | None = None
    llm_transport: Transport = urllib_transport
    telegram_transport: TelegramTransport = urllib_telegram_transport
    source: IntakeSource | None = None
    mail_drafts: MailDraftAdapter | None = None
    extra: dict[str, object] = field(default_factory=dict)


@dataclass
class App:
    settings: Settings
    layout: VaultLayout
    state: StateStore
    scanner: PHIScanner
    local_llm: LLMBackend
    cloud_llm: LLMBackend | None
    router: EscalationRouter
    kanban: KanbanStore
    rules: RulesStore
    decision_log: DecisionLog
    calibration: CalibrationEngine
    executor: Executor
    telegram: TelegramClient | None
    codec: CallbackCodec
    guard: OutboundGuard
    notifier: Notifier | None
    source: IntakeSource

    def pipeline(self) -> Pipeline:
        embedder = self.local_llm if isinstance(self.local_llm, OllamaClient) else None
        return Pipeline(
            source=self.source,
            gatekeeper=Gatekeeper(self.local_llm, self.scanner),
            airgap=ClinicalAirgap(
                hold_dir=self.state.clinical_hold_dir,
                llm=self.local_llm,
                enabled_egress_flags=self.settings.clinical_egress_flags,
            ),
            comms=KanbanComms(self.router, self.layout, self.scanner),
            research=ResearchMemory(
                self.layout.root, self.settings.zotero_export_paths, embedder=embedder
            ),
            calibration=self.calibration,
            rules=self.rules,
            executor=self.executor,
            state=self.state,
            scanner=self.scanner,
            notifier=self.notifier,
            signing_key=self.settings.action_signing_key,
        )

    def bot(self) -> WorkBot:
        if self.telegram is None or self.settings.telegram_allowed_user_id is None:
            raise RuntimeError("Telegram is not configured (token and allowed user id needed)")
        check_bot_separation(
            self.settings.telegram_work_bot_token, self.settings.telegram_family_bot_token
        )
        return WorkBot(
            client=self.telegram,
            allowed_user_id=self.settings.telegram_allowed_user_id,
            signing_key=self.settings.action_signing_key,
            executor=self.executor,
            state=self.state,
            codec=self.codec,
            guard=self.guard,
        )


def build_app(settings: Settings, overrides: Overrides | None = None) -> App:
    ov = overrides or Overrides()
    if settings.vault_path is None:
        raise RuntimeError("VAULT_PATH is not set")
    if len(settings.action_signing_key) < 32:
        raise RuntimeError("ACTION_SIGNING_KEY must be set (at least 32 characters)")
    layout = VaultLayout(settings.vault_path, settings.kanban_board)
    state = StateStore(settings.state_dir)
    lock_dir = state.root / "locks"
    scanner = PHIScanner(settings.clinical_keywords, settings.clinical_sender_domains)

    local = ov.local_llm or OllamaClient(
        settings.ollama_url,
        settings.ollama_model,
        embed_model=settings.ollama_embed_model,
        timeout=settings.ollama_timeout_s,
        transport=ov.llm_transport,
    )
    cloud = ov.cloud_llm
    if cloud is None and settings.cloud_configured:
        if settings.cloud_provider == "anthropic":
            cloud = AnthropicClient(
                settings.anthropic_api_key, settings.cloud_model, transport=ov.llm_transport
            )
        elif settings.cloud_provider == "gemini":
            cloud = GeminiClient(
                settings.gemini_api_key, settings.cloud_model, transport=ov.llm_transport
            )
    router = EscalationRouter(local, cloud, settings.allow_cloud_escalation, scanner)

    kanban = KanbanStore(layout.board, lock_dir)
    rules = RulesStore(layout.priority_rules, lock_dir)
    decision_log = DecisionLog(layout.decision_log, lock_dir)
    calibration = CalibrationEngine(rules, settings.graduation_threshold, settings.calibration_mode)

    mail_drafts: MailDraftAdapter
    if ov.mail_drafts is not None:
        mail_drafts = ov.mail_drafts
    elif settings.mail_draft_adapter == "macuse":
        try:
            mail_drafts = MacuseMailDraftAdapter(
                settings.macuse_bin, settings.macuse_mail_draft_args, state.drafts_dir
            )
        except AdapterNotConfigured:
            mail_drafts = FileMailDraftAdapter(state.drafts_dir)
    else:
        mail_drafts = FileMailDraftAdapter(state.drafts_dir)

    executor = Executor(
        signing_key=settings.action_signing_key,
        state=state,
        kanban=kanban,
        rules=rules,
        decision_log=decision_log,
        calibration=calibration,
        mail_drafts=mail_drafts,
        scanner=scanner,
    )

    codec = CallbackCodec(settings.action_signing_key)
    guard = OutboundGuard(scanner)
    telegram: TelegramClient | None = None
    notifier: Notifier | None = None
    if settings.telegram_work_bot_token and settings.telegram_allowed_user_id is not None:
        check_bot_separation(settings.telegram_work_bot_token, settings.telegram_family_bot_token)
        telegram = TelegramClient(settings.telegram_work_bot_token, ov.telegram_transport)
        notifier = Notifier(telegram, settings.telegram_allowed_user_id, codec, guard)

    if ov.source is not None:
        source = ov.source
    elif settings.macuse_mail_list_args:
        source = MacuseMailSource(settings.macuse_bin, shlex.split(settings.macuse_mail_list_args))
    else:
        source = JsonDropSource(
            settings.inbox_dir or (settings.state_dir / "inbox"), state.clinical_hold_dir
        )

    return App(
        settings=settings,
        layout=layout,
        state=state,
        scanner=scanner,
        local_llm=local,
        cloud_llm=cloud,
        router=router,
        kanban=kanban,
        rules=rules,
        decision_log=decision_log,
        calibration=calibration,
        executor=executor,
        telegram=telegram,
        codec=codec,
        guard=guard,
        notifier=notifier,
        source=source,
    )
