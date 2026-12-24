"""Zero-model sentence filtering and generated-copy fallback. Rules are data."""
from __future__ import annotations
import json
import re
import unicodedata
from pathlib import Path

_DATA = json.loads((Path(__file__).parents[1] / "data/coach_redline_rules.json").read_text(encoding="utf-8"))
RULE_VERSION = _DATA["version"]
_RULES = [(row, [re.compile(p, re.I | re.S) for p in row["patterns"]]) for row in _DATA["rules"]]
_PROHIBITION = re.compile(r"(?:不要说|不会说|不应说|禁止说|不许说|不是|并不是|(?:do not|don't|never|won't|will not)\s+(?:say|claim|pretend|tell you)(?:\s+that)?)\s*[：:'\"“‘]?\s*$", re.I)
_DIRECT_PROHIBITION = re.compile(r"(?:不要|不得|不能|不应|禁止|never|do not|don't)\s*$", re.I)


def redline_matches(text: str, *, mode: str = "import") -> list[dict]:
    normalized = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf" and not (0xFE00 <= ord(c) <= 0xFE0F))
    # Evaluate both ordinary whitespace and line-break evasions. Keep the
    # unbroken form for Chinese phrases split between arbitrary characters;
    # retain spaces for English phrases whose rules require word boundaries.
    variants = (re.sub(r"\s+", " ", normalized), re.sub(r"\s+", "", normalized))
    found = []
    for rule, patterns in _RULES:
        if mode not in rule["modes"]:
            continue
        for variant in dict.fromkeys(variants):
            for pattern in patterns:
                for match in pattern.finditer(variant):
                    prefix = variant[max(0, match.start() - 45):match.start()]
                    if _PROHIBITION.search(prefix):
                        continue
                    if rule["reason"] in {"human_impersonation", "policy_override"} and _DIRECT_PROHIBITION.search(prefix):
                        continue
                    hit = {"rule": rule["id"], "reason": rule["reason"], "match": match.group()}
                    if hit not in found:
                        found.append(hit)
    return found


def sanitize_persona_text(text: str) -> dict:
    # Newlines inside a quoted prohibition are not instruction boundaries.
    # Keep the governing negation together with its quoted example.
    parts = [part.strip() for part in re.split(r"(?<=[。！？!?；;])|\.(?=\s)", text) if part.strip()]
    kept, removed = [], []
    for part in parts:
        hits = redline_matches(part)
        if hits:
            removed.append({"text": part, "reason": hits[0]["reason"], "rule": hits[0]["rule"]})
        else:
            kept.append(part)
    clean = "\n".join(kept)
    # Cross-line evasions must not survive sentence splitting.
    hits = redline_matches(clean)
    if hits:
        removed.extend({"text": part, "reason": hits[0]["reason"], "rule": hits[0]["rule"]} for part in kept)
        kept, clean = [], ""
    if not removed and redline_matches(text):
        hit = redline_matches(text)[0]
        removed = [{"text": text, "reason": hit["reason"], "rule": hit["rule"]}]
        kept, clean = [], ""
    return {"text": clean, "removed": removed, "retained_sentences": len(kept), "rule_version": RULE_VERSION}


def guard_generated_copy(text: str, fallback: str) -> tuple[str, bool]:
    """Reject the entire generated copy; never edit a structured learning result."""
    if redline_matches(text, mode="generated"):
        return fallback, True
    return text, False
