"""Research memory: cross-link non-clinical tasks to vault notes and Zotero exports.

Read-only by construction: files are only ever opened for reading, nothing is
written back. Scoring is a small local TF-IDF over note titles and text (and, if
``OLLAMA_EMBED_MODEL`` is set, a local-embedding re-rank). It refuses clinical
items: it only accepts a ``ClearedItem``.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from agents.schemas import ResearchRerankOutput, json_schema
from kanban_core.llm import LLMBackend, LLMError, OllamaClient
from kanban_core.models import ClearedItem
from kanban_core.prompts import load_prompt
from kanban_core.roles import require_tool
from obsidian.vault import EXCLUDED_DIRS

ROLE: Final = "research_memory"
TOKEN = re.compile(r"[a-z][a-z0-9'-]{2,}")
STOPWORDS = frozenset(
    """
    the and for with that this from your you are was have has not but can will about into
    please thanks thank regards dear best re fwd fw our their them they there here what
    when would could should just also been were which who how all any some more most other
    """.split()  # noqa: SIM905
)
BIB_ENTRY = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,(.*?)\n\}", re.DOTALL)
BIB_TITLE = re.compile(r"\btitle\s*=\s*[{\"](.+?)[}\"]\s*,?\s*$", re.IGNORECASE | re.MULTILINE)
MAX_NOTE_BYTES = 200_000


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOPWORDS]


@dataclass(frozen=True)
class Doc:
    key: str  # note title or citation key
    kind: str  # "note" | "citation"
    text: str


@dataclass
class ResearchLinks:
    notes: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)

    def as_wikilinks(self) -> list[str]:
        return [f"[[{n}]]" for n in self.notes] + [f"@{c}" for c in self.citations]


def load_vault_docs(vault: Path) -> list[Doc]:
    docs: list[Doc] = []
    if not vault.is_dir():
        return docs
    for path in sorted(vault.rglob("*.md")):
        rel = path.relative_to(vault)
        if rel.parts and rel.parts[0] in EXCLUDED_DIRS:
            continue
        if path.name.startswith("_") or path.stat().st_size > MAX_NOTE_BYTES:
            continue
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            docs.append(Doc(path.stem, "note", path.stem + " " + path.stem + " " + fh.read()))
    return docs


def load_zotero_docs(paths: tuple[Path, ...]) -> list[Doc]:
    docs: list[Doc] = []
    for path in paths:
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        if path.suffix.lower() == ".json":
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            items = data if isinstance(data, list) else data.get("items", [])
            for it in items:
                if isinstance(it, dict):
                    key = str(it.get("citation-key") or it.get("id") or "")
                    title = str(it.get("title") or "")
                    if key and title:
                        docs.append(Doc(key, "citation", title + " " + str(it.get("abstract", ""))))
        else:
            for m in BIB_ENTRY.finditer(raw + "\n"):
                key, body = m.group(1), m.group(2)
                t = BIB_TITLE.search(body)
                if t:
                    docs.append(Doc(key, "citation", t.group(1).replace("{", "").replace("}", "")))
    return docs


@dataclass
class ResearchMemory:
    vault: Path
    zotero_paths: tuple[Path, ...] = ()
    embedder: OllamaClient | None = None
    reranker: LLMBackend | None = (
        None  # optional local model re-rank via prompts/research_memory.md
    )
    min_score: float = 0.15
    _docs: list[Doc] | None = None

    def _index(self) -> list[Doc]:
        if self._docs is None:
            require_tool(ROLE, "read_vault")
            docs = load_vault_docs(self.vault)
            if self.zotero_paths:
                require_tool(ROLE, "read_zotero")
                docs += load_zotero_docs(self.zotero_paths)
            self._docs = docs
        return self._docs

    def link(self, item: ClearedItem, extra_text: str = "", limit: int = 3) -> ResearchLinks:
        if not isinstance(item, ClearedItem) or item.clearance != "non_clinical":
            raise PermissionError("research memory only handles Gatekeeper-cleared items")
        docs = self._index()
        if not docs:
            return ResearchLinks()
        query = tokenize(f"{item.subject} {item.subject} {extra_text} {item.body[:2000]}")
        if not query:
            return ResearchLinks()
        doc_tokens = [Counter(tokenize(d.text)) for d in docs]
        n = len(docs)
        df: Counter[str] = Counter()
        for c in doc_tokens:
            df.update(c.keys())
        q = Counter(query)
        scores: list[tuple[float, Doc]] = []
        for d, c in zip(docs, doc_tokens, strict=True):
            total = sum(c.values()) or 1
            s = 0.0
            for term, qn in q.items():
                if term in c:
                    idf = math.log(1 + n / df[term])
                    s += qn * (c[term] / total) ** 0.5 * idf
            norm = s / math.sqrt(sum(q.values()))
            if norm >= self.min_score:
                scores.append((norm, d))
        scores.sort(key=lambda t: (-t[0], t[1].key))
        top = self._rerank(query, [d for _, d in scores[: limit * 4]])
        top = self._llm_pick(f"{item.subject}. {extra_text}", top)
        links = ResearchLinks()
        for d in top:
            bucket = links.notes if d.kind == "note" else links.citations
            if len(bucket) < limit and d.key not in bucket:
                bucket.append(d.key)
        return links

    def _rerank(self, query: list[str], candidates: list[Doc]) -> list[Doc]:
        if self.embedder is None or not candidates or not self.embedder.embed_model:
            return candidates
        try:
            vecs = self.embedder.embed([" ".join(query)] + [d.text[:2000] for d in candidates])
        except LLMError:
            return candidates
        qv, rest = vecs[0], vecs[1:]

        def cos(a: list[float], b: list[float]) -> float:
            num = sum(x * y for x, y in zip(a, b, strict=False))
            den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1.0
            return num / den

        ranked = sorted(zip(candidates, rest, strict=True), key=lambda t: -cos(qv, t[1]))
        return [d for d, _ in ranked]

    def _llm_pick(self, task: str, candidates: list[Doc]) -> list[Doc]:
        if self.reranker is None or not candidates:
            return candidates
        if self.reranker.kind != "local":
            raise PermissionError("research memory may only re-rank with a local model")
        notes = [d for d in candidates if d.kind == "note"]
        cites = [d for d in candidates if d.kind == "citation"]
        system, user = load_prompt("research_memory").render(
            task=task,
            notes="\n".join(f"- {d.key}" for d in notes) or "(none)",
            citations="\n".join(f"- {d.key}" for d in cites) or "(none)",
        )
        try:
            out = ResearchRerankOutput.model_validate(
                self.reranker.generate_json(system, user, json_schema(ResearchRerankOutput))
            )
        except (LLMError, ValidationError):
            return candidates
        by_key = {(d.kind, d.key): d for d in candidates}
        picked = [by_key[("note", k)] for k in out.notes if ("note", k) in by_key]
        picked += [by_key[("citation", k)] for k in out.citations if ("citation", k) in by_key]
        return picked or candidates
