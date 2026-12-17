"""Closed internal vocabularies shared by domain and transport adapters."""

from enum import StrEnum
from typing import NewType

ExternalToolName = NewType("ExternalToolName", str)


class AgentNode(StrEnum):
    PLANNER = "planner"
    EXECUTOR = "executor"
    CRITIC = "critic"
    ANSWER = "answer"
    END = "end"


class LLMRole(StrEnum):
    """Who is calling the model: the unit cost, latency and failures are reported by."""

    TRIAGE = "triage"
    PLANNER = "planner"
    TOOL_PLAN = "tool_plan"
    CRITIC = "critic"
    COMPOSER = "composer"
    ENTAILMENT = "entailment"
    REGISTER_UPDATE = "register_update"
    REGISTER_VERIFY = "register_verify"
    EXTRACTION = "extraction"
    ENTITY_MERGE = "entity_merge"
    EMBEDDING = "embedding"
    UNKNOWN = "unknown"


class RetrievalTool(StrEnum):
    GRAPH_NEIGHBORS = "graph_neighbors"
    GRAPH_PATH = "graph_path"
    GRAPH_SUBGRAPH = "graph_subgraph"
    VECTOR_SEARCH = "vector_search"
    FULLTEXT_SEARCH = "fulltext_search"
    CACHE = "cache"


type ToolName = RetrievalTool | ExternalToolName


GRAPH_TOOLS = frozenset(
    {RetrievalTool.GRAPH_NEIGHBORS, RetrievalTool.GRAPH_PATH, RetrievalTool.GRAPH_SUBGRAPH}
)


class ToolArgument(StrEnum):
    ENTITY = "entity"
    NAME = "name"
    SOURCE = "source"
    TARGET = "target"
    ENTITIES = "entities"
    SEEDS = "seeds"
    QUERY = "query"
    MAX_HOPS = "max_hops"
    RELATION_TYPES = "relation_types"
    TOP_K = "top_k"


class CriticMode(StrEnum):
    PLANNED = "planned"
    LLM = "llm"
    TIERED = "tiered"
    OFFLINE = "offline"


class CriticAction(StrEnum):
    SUFFICIENT = "sufficient"
    NEXT_HOP = "next_hop"
    REWRITE = "rewrite"
    GIVE_UP = "give_up"


class StepAction(StrEnum):
    FAST_PATH = "fast_path"


class FusionMethod(StrEnum):
    RRF = "rrf"
    CONCAT = "concat"


class RerankKind(StrEnum):
    NONE = "none"
    LEXICAL = "lexical"
    HTTP = "http"
    LOCAL = "local"


class RetrievalChannel(StrEnum):
    """Where a candidate came from — and the health vocabulary of a query run (O-9).

    ``FUSION`` labels candidates produced by RRF rather than by one channel;
    ``RERANK`` / ``EMBEDDING`` / ``LLM`` are dependencies a channel needs and are
    reported separately, so an embedder 401 stays distinguishable from an
    unreachable vector or graph store.
    """

    VECTOR = "vector"
    GRAPH = "graph"
    FULLTEXT = "fulltext"
    FUSION = "fusion"
    RERANK = "rerank"
    EMBEDDING = "embedding"
    LLM = "llm"


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class QueryRoute(StrEnum):
    AGENTIC = "agentic"
    FAST_PATH = "fast_path"
    BASELINE = "baseline"
    CHITCHAT = "chitchat"


class StreamEvent(StrEnum):
    ANSWER = "answer"
    ERROR = "error"
    CACHE_HIT = "cache_hit"
    HOP_DONE = "hop_done"
    SUB_QUESTION = "sub_question"
    THINKING = "thinking"
    TRIAGE = "triage"
    # A query run finished with one or more channels degraded (O-9). Clients that
    # do not know the event ignore it, so emitting it is backward compatible.
    DEGRADED = "degraded"
    # Fast Answer handed over to Deep Reasoning (plan L-08): {from, to, reason, engine}.
    ESCALATED = "escalated"
    FINAL_CHAIN = "__final_chain__"


class GraphStreamMode(StrEnum):
    UPDATES = "updates"
    VALUES = "values"


class PromptName(StrEnum):
    RESEARCHER = "researcher"
    VERIFY_BATCH = "verify_batch"
    REVIEW_ADVICE = "review_advice"
    DOCUMENT_SUMMARY = "document_summary"
    COMMUNITY_SUMMARY = "community_summary"
    GLOBAL_MAP = "global_map"
    GLOBAL_REDUCE = "global_reduce"
    GLOBAL_VERIFY = "global_verify"
    OPEN_EXTRACT = "open_extract"
    OPEN_RESOLUTION = "open_resolution"
    ANSWER = "answer"
    CRITIC = "critic"
    ENTAILMENT = "entailment"
    EXECUTOR = "executor"
    EXTRACT = "extract"
    PLANNER = "planner"
    REGISTER_BUDGET = "register_budget"
    REGISTER_FORCE_ANSWER = "register_force_answer"
    REGISTER_INIT = "register_init"
    REGISTER_STATE = "register_state"
    REGISTER_SYSTEM = "register_system"
    REGISTER_UPDATE = "register_update"
    REGISTER_VERIFY = "register_verify"


class RequirementStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    RESOLVED = "resolved"
    RETIRED = "retired"


class SubQuestionStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"


class IngestStatus(StrEnum):
    PARTIAL = "partial"
    QUEUED = "queued"
    EXTRACTING = "extracting"
    REVIEW = "review"
    DONE = "done"
    FAILED = "failed"
    EMPTY = "empty"


class ReviewType(StrEnum):
    EXTRACTION = "extraction"
    RESOLUTION = "resolution"
    CONFLICT = "conflict"
    SPOTCHECK = "spotcheck"
    FEEDBACK = "feedback"


class ReviewStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SKIPPED = "skipped"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    SKIP = "skip"


class MergeAction(StrEnum):
    MERGE = "merge"
    KEEP_SEPARATE = "keep_separate"
    UNCERTAIN = "uncertain"


class ResolutionMethod(StrEnum):
    EXACT_NORMALIZED = "exact_norm"
    SIMILARITY = "similarity"
    ALIAS = "alias"
