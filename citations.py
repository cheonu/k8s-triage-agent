"""Keep only the claims that cite evidence that was really collected.

The model's answer is untrusted input. A claim survives only if it is a dict
with text and a list of citations, and every id it cites exists.
"""

from __future__ import annotations

from typing import Any
import re

def numbers_in(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?", text)

def numbers_missing(text: str, cites: list[str],
                    evidence_text: dict[str, str]) -> list[str]:
    """Numbers in the claim that appear in none of the cited evidence.
    Evidence ids such as E2 are removed from the claim first, so the 2
    in "see E2" is not treated as a value."""
    seen: set[str] = set()
    for evidence_id in cites:
        seen.update(numbers_in(evidence_text.get(evidence_id, "")))
    claimed = numbers_in(re.sub(r"\bE\d+\b", "", text))
    return [n for n in claimed if n not in seen]


def check_citations(claims: Any, evidence_ids: list[str],
                    evidence_text: dict[str, str] | None = None
                    ) -> dict[str, Any]:
    """Split claims into kept and dropped.

    claims        what the model returned: a list of {"text", "cites"}
    evidence_ids  the ids of evidence actually collected, for example
                  ["E1", "E2"]
    evidence_text optional: id -> the evidence written out as text. When
                  given, every number in a claim must appear in the
                  evidence that claim cites.

    Returns {"kept": [...], "dropped": [{"text", "reason"}]}.
    """
    known = set(evidence_ids)
    kept, dropped = [], []
    if not isinstance(claims, list):
        return {"kept": [], "dropped": [{"text": None,
                                         "reason": "answer was not a list"}]}
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
            dropped.append({"text": None, "reason": "malformed claim"})
            continue
        text = claim["text"]
        if not text.strip():
            dropped.append({"text": text, "reason": "empty claim"})
            continue
        cites = claim.get("cites")
        if not isinstance(cites, list) or not cites:
            dropped.append({"text": text, "reason": "no citation"})
            continue
        unknown = [c for c in cites if c not in known]
        if unknown:
            dropped.append({"text": text,
                            "reason": f"cites unknown evidence {unknown}"})
            continue
        if evidence_text is not None:
            missing = numbers_missing(text, cites, evidence_text)
            if missing:
                dropped.append({"text": text, "reason":
                                f"numbers not in cited evidence {missing}"})
                continue
        kept.append({"text": text, "cites": cites})
    return {"kept": kept, "dropped": dropped}
