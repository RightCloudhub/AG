"""Targeted repair hints for the one citation-intercept regenerate pass (BL-02)."""

from agentic_graphrag.generation.entailment import REPAIR_HINTS as ENTAILMENT_REPAIR_HINTS

# Keyed by the exact reasons ``validate_answered_claims`` returns. The regenerate
# pass costs a second STRONG call, so it must be told what actually failed: the
# previous generic "add evidence_ids" text could never repair a lexical-support
# failure, which made the retry deterministic waste (docs/design/BUSINESS_LOGIC.md BL-02).
REPAIR_HINTS: dict[str, str] = {
    "no claims": (
        "Your previous answer carried no claims at all. Split the answer into short "
        "factual claims and bind each one to the evidence it rests on."
    ),
    "claim missing evidence_ids": (
        "One or more claims had an empty evidence_ids list. Every claim MUST cite at "
        "least one bracketed id from the evidence list above."
    ),
    "claim evidence_ids not in retrieved set": (
        "One or more claims cited an id that does not appear in the evidence list. Use "
        "ONLY the bracketed ids shown above, verbatim; never invent an id."
    ),
    "claim text not supported by cited evidence content": (
        "One or more claims cited evidence whose text does not state what the claim "
        "asserts — the ids were valid but the content did not match. Restate each claim "
        "in the wording of the evidence you cite, naming the exact entity that evidence "
        "points to, and do not lean on an edge that asserts a different relation. If no "
        "evidence states it, drop the claim and lower status to partial or no_answer."
    ),
}
REPAIR_HINTS.update(ENTAILMENT_REPAIR_HINTS)
DEFAULT_REPAIR_HINT = "Re-ground every claim in the evidence above, citing ids exactly as shown."


def repair_instruction(reason: str) -> str:
    hint = REPAIR_HINTS.get(reason, DEFAULT_REPAIR_HINT)
    return f"\n\nIMPORTANT — your previous answer was rejected ({reason}). {hint}"
