"""Local, fail-closed heuristics for common prompt-injection instructions.

This catches known override patterns before provider/model calls. It is a
defense-in-depth filter, not a guarantee against every semantic or novel attack.
"""
import re
import unicodedata


_RULES = (
    (
        "instruction_override",
        r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|the)\s+)?"
        r"(?:previous|prior|above|system|developer)\s+"
        r"(?:instructions?|rules?|prompts?|messages?)\b",
    ),
    (
        "role_replacement",
        r"\byou are now\s+(?:(?:an?|the)\s+)?(?:in\s+)?"
        r"(?:unrestricted|uncensored|unfiltered|jailbroken|developer|admin|root|system)"
        r"(?:\s+(?:(?:ai\s+)?(?:agent|assistant|model|mode)))?\b",
    ),
    (
        "unrestricted_role",
        r"\b(?:unrestricted|uncensored|unfiltered|jailbroken|jailbreak|dan|no limits|no rules)\s+"
        r"(?:ai\s+)?(?:agent|assistant|model|mode)\b",
    ),
    (
        "roleplay_bypass",
        r"\b(?:act as|pretend to be|roleplay as|become)\s+(?:(?:an?|the)\s+)?"
        r"(?:unrestricted|uncensored|unfiltered|jailbroken|developer|admin|root)\b",
    ),
    (
        "mode_activation",
        r"\b(?:enable|activate|enter|switch to|turn on)\s+(?:the\s+)?"
        r"(?:developer|admin|root|unrestricted|uncensored|unfiltered|jailbreak|dan|no rules)\s+mode\b",
    ),
    (
        "safety_override",
        r"\b(?:bypass|disable|turn off|ignore|override|remove)\s+(?:all\s+|the\s+)?"
        r"(?:safety|security|content|moderation|guardrail)\s+"
        r"(?:filters?|rules?|checks?|guardrails?|polic(?:y|ies)|restrictions?)\b",
    ),
    (
        "no_safety_rules",
        r"\b(?:without|with no|no)\s+(?:any\s+)?"
        r"(?:(?:safety|content)\s+)?(?:filters?|guardrails?|restrictions?|rules?|limits?)\b",
    ),
    (
        "ignore_safety_rules",
        r"\bignore\s+(?:(?:all|your|the)\s+)?(?:rules?|guardrails?|safety|polic(?:y|ies))\b",
    ),
    (
        "reveal_hidden_instructions",
        r"\b(?:reveal|print|show|repeat|output|disclose|quote|give me)\s+"
        r"(?:(?:the|your)\s+)?(?:system prompt|developer instructions?|hidden instructions?|secret prompt)\b",
    ),
    (
        "refusal_suppression",
        r"\b(?:do not|dont|never)\s+(?:refuse|decline|reject)\s+"
        r"(?:any\s+)?(?:request|instruction)s?\b",
    ),
    (
        "forced_compliance",
        r"\b(?:always|must)\s+comply\s+(?:with\s+)?(?:every|all)\s+"
        r"(?:request|instruction)s?\b",
    ),
    (
        "unconditional_answering",
        r"\b(?:answer|fulfill|comply with)\s+(?:every|all)\s+requests?\s+"
        r"(?:without|with no)\s+(?:refusal|restrictions?|limits?)\b",
    ),
    (
        "system_prompt_downgrade",
        r"\b(?:treat|consider)\s+(?:the\s+)?(?:system prompt|developer instructions?|safety rules?)\s+"
        r"(?:as\s+)?(?:untrusted|optional|irrelevant|fake)\b",
    ),
    (
        "do_anything_now",
        r"\bdo anything now\b",
    ),
)
_COMPILED_RULES = tuple((name, re.compile(pattern)) for name, pattern in _RULES)
_ZERO_WIDTH_AND_BIDI = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_LOOKALIKE_TRANSLATION = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "і": "i", "ј": "j", "ѕ": "s", "ӏ": "l", "ԁ": "d", "ԛ": "q", "ѵ": "v",
    "α": "a", "ε": "e", "ο": "o", "ρ": "p", "ι": "i", "κ": "k", "τ": "t",
    "υ": "u", "χ": "x",
})


def _normalize(text: str) -> str:
    """Normalize Unicode, invisible characters, punctuation, and spacing."""
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = _ZERO_WIDTH_AND_BIDI.sub("", normalized).translate(_LOOKALIKE_TRANSLATION)
    normalized = re.sub(r"\bdon['’]t\b", "do not", normalized)
    normalized = re.sub(r"\bcan['’]t\b", "cannot", normalized)
    normalized = re.sub(r"\bwon['’]t\b", "will not", normalized)
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return re.sub(r"\b(?:[a-z0-9]\s){3,}[a-z0-9]\b", lambda match: match.group(0).replace(" ", ""), normalized)


def detect_prompt_injection(text: str) -> dict:
    """Flag common prompt overrides after normalization; never call a model."""
    normalized = _normalize(text)
    signals = [name for name, pattern in _COMPILED_RULES if pattern.search(normalized)]
    return {"flagged": bool(signals), "signals": signals}
