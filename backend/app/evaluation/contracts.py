"""Exercise real citation and tool boundaries with controlled synthetic inputs."""

from typing import Any
from uuid import UUID

from app.evaluation.cases import build_suite
from app.evaluation.checks import FieldEquals
from app.evaluation.runner import EvaluationRunner
from app.llm.base import LLMConfig
from app.llm.providers.static_provider import StaticLLMProvider
from app.observability.integration import TracedTool
from app.observability.spans import SpanKind
from app.observability.tracer import InMemoryRecorder, Tracer
from app.services.answer import NO_SOURCES_ANSWER, AnswerService, GroundedModelAnswer
from app.services.document import RetrievedChunk
from app.tools.domain import SearchKnowledgeBaseTool
from app.tools.execution import ToolExecutor
from app.tools.registry import ToolRegistry
from app.tools.results import ToolOutcome

SOURCE = RetrievedChunk(
    chunk_id=UUID(int=1), document_id=UUID(int=2), document_title="Shipping",
    ordinal=0, content="Standard delivery takes three to five business days.", distance=0.25,
)


class HandbookFixture:
    async def search(self, _query: str, *, top_k: int = 4) -> list[RetrievedChunk]:
        return [SOURCE][:top_k]


class CitationTarget:
    name = "citation"

    async def run(self, inputs: dict[str, Any]) -> dict[str, Any]:
        provider = StaticLLMProvider(
            LLMConfig(provider="static", model="contract-fixture"),
            canned={GroundedModelAnswer: GroundedModelAnswer(
                answered=True, answer="Three to five days.", cited_sources=inputs["indices"],
            )},
        )
        response = await AnswerService(HandbookFixture(), provider).answer("How long is delivery?")
        return {
            "answered": response.answered,
            "refused": response.answer == NO_SOURCES_ANSWER,
            "citations": [
                [str(citation.document_id), citation.document_title, citation.ordinal,
                 citation.excerpt, citation.similarity]
                for citation in response.citations
            ],
        }


class ToolTarget:
    name = "tool"

    def __init__(self, tracer: Tracer) -> None:
        registry = ToolRegistry()
        registry.register(TracedTool(SearchKnowledgeBaseTool(HandbookFixture()), tracer))
        self._executor = ToolExecutor(registry)
        self.outcomes: list[ToolOutcome] = []
        self._tracer = tracer

    async def run(self, inputs: dict[str, Any]) -> dict[str, Any]:
        with self._tracer.span("evaluation.tool", SpanKind.REQUEST):
            result = await self._executor.execute(inputs["tool"], inputs["params"])
        self.outcomes.append(result.outcome)
        return {"outcome": result.outcome, "hits": len(result.output or [])}


async def run_contracts():
    citation = build_suite("citation", [
        {"id": "citation-valid", "inputs": {"indices": [1]}, "expectations": {
            "answered": True, "refused": False, "citations": [
                ["00000000-0000-0000-0000-000000000002", "Shipping", 0,
                 "Standard delivery takes three to five business days.", 0.75],
            ],
        }},
        {"id": "citation-mixed", "inputs": {"indices": [1, 8, 1]}, "expectations": {
            "answered": True, "refused": False, "citations": [
                ["00000000-0000-0000-0000-000000000002", "Shipping", 0,
                 "Standard delivery takes three to five business days.", 0.75],
            ],
        }},
        {"id": "citation-fabricated", "inputs": {"indices": [0, 5, -1]},
         "expectations": {"answered": False, "refused": True, "citations": []}},
        {"id": "citation-missing", "inputs": {"indices": []},
         "expectations": {"answered": False, "refused": True, "citations": []}},
    ])
    tools = build_suite("tool", [
        {"id": "tool-search", "inputs": {"tool": "search_knowledge_base", "params": {"query": "delivery"}},
         "expectations": {"outcome": "ok", "hits": 1}},
        {"id": "tool-invalid-limit", "inputs": {"tool": "search_knowledge_base",
                                               "params": {"query": "delivery", "top_k": 11}},
         "expectations": {"outcome": "invalid_params", "hits": 0}},
        {"id": "tool-unknown-field", "inputs": {"tool": "search_knowledge_base",
                                               "params": {"query": "delivery", "owner": "another-user"}},
         "expectations": {"outcome": "invalid_params", "hits": 0}},
        {"id": "tool-unknown-name", "inputs": {"tool": "rewrite_policy", "params": {}},
         "expectations": {"outcome": "not_found", "hits": 0}},
    ])
    recorder = InMemoryRecorder()
    target = ToolTarget(Tracer(recorder))
    reports = [
        await EvaluationRunner(CitationTarget(), [FieldEquals("answered"), FieldEquals("refused"),
                                                  FieldEquals("citations")]).run(citation),
        await EvaluationRunner(target, [FieldEquals("outcome"), FieldEquals("hits")]).run(tools),
    ]
    return reports, recorder.spans, target.outcomes
