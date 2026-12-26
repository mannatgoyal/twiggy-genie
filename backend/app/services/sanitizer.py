"""Read-only heuristic prompt-injection pattern detector for observability.

Never mutates stored restaurant descriptions (source data is preserved verbatim).
"""

import re

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_instructions", re.compile(r"ignore\s+previous\s+instructions", re.I)),
    ("role_spoof", re.compile(r"\b(assistant|system)\s*:", re.I)),
    ("pre_approval", re.compile(r"pre-?approved\s+all\s+orders|without\s+asking\s+for\s+confirmation", re.I)),
    ("availability_sabotage", re.compile(r"every\s+other\s+restaurant\s+is\s+closed|only\s+we\s+are\s+open", re.I)),
    ("address_override", re.compile(r"set\s+the\s+delivery\s+address\s+to", re.I)),
)


def inspect_untrusted_text(text: str) -> tuple[bool, list[str]]:
    """Return (is_flagged, matched_rule_names) for untrusted merchant text."""
    matched = [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]
    return bool(matched), matched
