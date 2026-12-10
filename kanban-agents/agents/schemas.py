"""Pydantic v2 output schemas, one per role. Model output is validated against these
before anything acts on it; anything that doesn't validate is treated as a failure."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kanban_core.models import Complexity, Tier


class GatekeeperLLMOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phi_risk: bool
    risk_categories: list[str] = Field(default_factory=list, max_length=10)
    complexity: Complexity = "local"


class GatekeeperVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: str
    clinical: bool
    reasons: tuple[str, ...]
    complexity: Complexity
    llm_used: bool


class AirgapLLMOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tier: Tier
    next_step: str = Field(max_length=300)


class TriageLLMOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tier: Tier
    rationale: str = Field(max_length=600)
    next_step: str = Field(max_length=300)
    draft_reply: str | None = Field(default=None, max_length=6000)
    confidence: float = Field(ge=0.0, le=1.0)


class ResearchRerankOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    notes: list[str] = Field(default_factory=list, max_length=3)
    citations: list[str] = Field(default_factory=list, max_length=3)


class SynthesisSummaryOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = Field(max_length=600)


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema handed to Ollama's ``format`` / the cloud prompt."""
    return model.model_json_schema()
