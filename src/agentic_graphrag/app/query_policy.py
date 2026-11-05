"""Resolve a request's tier preference into one immutable policy (plan C-01).

The same table applies to HTTP, SSE and CLI after input screening:

| ``mode``    | ``force_agentic`` | effective policy                                  |
|-------------|-------------------|---------------------------------------------------|
| omitted     | false             | configured ``enable_triage``; disabled → deep     |
| omitted     | true              | force deep (legacy)                               |
| ``auto``    | false             | configured ``enable_triage``, as above            |
| ``fast``    | false             | conservative tier routing even with triage off    |
| ``deep``    | any               | force deep                                        |
| auto / fast | true              | rejected with 422 by ``QueryRequest``             |

Public mode never selects a provider or flips the register flag.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from agentic_graphrag.app.contracts import QueryMode, QueryRequest

MODE_OMITTED = "omitted"


@dataclass(frozen=True)
class QueryPolicy:
    """Effective per-request tier policy; never mutates shared configuration."""

    requested_mode: str
    triage: bool
    force_deep: bool
    fast_preference: bool
    policy_version: str
    # Engine/model/rules identity; prompts need a restart, which clears the memory cache.
    engine_identity: str = ""

    def cache_key(self) -> str:
        """Stable identity of the routing behavior for answer-cache keys (C-04)."""
        raw = (
            f"{self.policy_version}|triage={int(self.triage)}|deep={int(self.force_deep)}"
            f"|fast={int(self.fast_preference)}|{self.engine_identity}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def resolve_policy(
    req: QueryRequest,
    *,
    enable_triage: bool,
    policy_version: str,
    engine_identity: str = "",
) -> QueryPolicy:
    """Apply the C-01 table; contradictions were already rejected at validation."""
    mode = req.mode
    requested = mode.value if mode is not None else MODE_OMITTED
    triage, force_deep, fast = enable_triage, False, False
    if mode is QueryMode.DEEP or req.force_agentic:
        triage, force_deep = False, True
    elif mode is QueryMode.FAST:
        triage, fast = True, True
    # omitted / auto keep configured triage; the pipeline runs deep when it is off.
    return QueryPolicy(
        requested_mode=requested,
        triage=triage,
        force_deep=force_deep,
        fast_preference=fast,
        policy_version=policy_version,
        engine_identity=engine_identity,
    )
