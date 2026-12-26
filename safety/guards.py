"""
Safety utilities:
1. Microsoft Presidio and a local email matcher detect and mask PII.
2. Prompts containing PII are stopped before moderation or generation calls.
3. OpenAI Moderation screens PII-free prompts and locally sanitized outputs.
4. Guardrails AI DetectPII validates sanitized text.

The same OPENAI_API_KEY used by the LLM is used for Moderation.
Guardrails DetectPII and Presidio run locally and do not need an API key.
"""
import os
import re
from functools import lru_cache

from openai import OpenAI
from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

from guardrails import Guard
from guardrails_ai.detect_pii import DetectPII


class SafetyCheckError(RuntimeError):
    """Raised when a required safety service is unavailable or misconfigured."""


# Standard Presidio entities supported by the Guardrails DetectPII validator.
GUARDRAILS_PII_ENTITIES = [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "IP_ADDRESS",
]

# Extra local recognizers for common Indian identifiers.
CUSTOM_PII_ENTITIES = ["IN_AADHAAR", "IN_PAN"]
PII_ENTITIES = GUARDRAILS_PII_ENTITIES + CUSTOM_PII_ENTITIES
EMAIL_ADDRESS_PATTERN = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w.-])",
    re.IGNORECASE,
)

MODERATION_MODEL = os.getenv("OPENAI_MODERATION_MODEL", "omni-moderation-latest")


@lru_cache(maxsize=1)
def get_openai_client() -> OpenAI:
    """Return one OpenAI client using the application's existing API key."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise SafetyCheckError("OPENAI_API_KEY is missing; moderation cannot run.")
    return OpenAI(api_key=api_key)


@lru_cache(maxsize=1)
def get_analyzer() -> AnalyzerEngine:
    """Create Presidio analyzer and register India-specific Aadhaar/PAN patterns."""
    analyzer = AnalyzerEngine()

    aadhaar = PatternRecognizer(
        supported_entity="IN_AADHAAR",
        patterns=[
            Pattern(
                name="aadhaar_12_digits",
                regex=r"\b[2-9]\d{3}\s?\d{4}\s?\d{4}\b",
                score=0.65,
            )
        ],
        context=["aadhaar", "uid", "uidai"],
    )
    pan = PatternRecognizer(
        supported_entity="IN_PAN",
        patterns=[
            Pattern(
                name="pan_card",
                regex=r"\b[A-Z]{5}[0-9]{4}[A-Z]\b",
                score=0.75,
            )
        ],
        context=["pan", "pancard", "income tax"],
    )
    analyzer.registry.add_recognizer(aadhaar)
    analyzer.registry.add_recognizer(pan)
    return analyzer


@lru_cache(maxsize=1)
def get_anonymizer() -> AnonymizerEngine:
    """Create Presidio anonymizer."""
    return AnonymizerEngine()


@lru_cache(maxsize=1)
def get_pii_guard() -> Guard:
    """Create Guardrails AI DetectPII validator with fail-closed behavior."""
    validator = DetectPII(pii_entities=GUARDRAILS_PII_ENTITIES, on_fail="exception")
    return Guard().use(validator)


def run_openai_moderation(text: str) -> dict:
    """
    Use OpenAI's standalone Moderations endpoint.

    It uses the same OPENAI_API_KEY as ChatGPT model calls.
    It does not require a separate moderation API key.
    """
    if not text.strip():
        return {"flagged": False, "categories": []}

    try:
        response = get_openai_client().moderations.create(
            model=MODERATION_MODEL,
            input=text,
        )
        result = response.results[0]
        categories = [
            category
            for category, flagged in result.categories.model_dump().items()
            if flagged
        ]
        return {"flagged": bool(result.flagged), "categories": categories}
    except Exception as exc:
        # Fail closed: never proceed if moderation cannot be reached.
        raise SafetyCheckError(
            f"OpenAI Moderation check failed; workflow stopped: {exc}"
        ) from exc


def detect_and_mask_pii(text: str) -> dict:
    """
    Detect PII with Presidio, mask all detected spans, then validate the masked
    text with Guardrails AI DetectPII. Returns entity names, not original values.
    """
    if not text:
        return {
            "pii_detected": False,
            "pii_entities": [],
            "sanitized_text": text,
        }

    try:
        # Scrub email addresses deterministically before Presidio and before any
        # call to OpenAI Moderation. Presidio remains responsible for the other
        # configured PII types.
        email_detected = bool(EMAIL_ADDRESS_PATTERN.search(text))
        locally_scrubbed = EMAIL_ADDRESS_PATTERN.sub("XXXX", text)
        if email_detected:
            return {
                "pii_detected": True,
                "pii_entities": ["EMAIL_ADDRESS"],
                "sanitized_text": locally_scrubbed,
            }
        analyzer_results = get_analyzer().analyze(
            text=locally_scrubbed,
            entities=PII_ENTITIES,
            language="en",
        )
        detected_entity_set = {item.entity_type for item in analyzer_results}
        detected_entities = sorted(detected_entity_set)
        pii_detected = bool(analyzer_results)

        if analyzer_results:
            anonymized = get_anonymizer().anonymize(
                text=locally_scrubbed,
                analyzer_results=analyzer_results,
                operators={
                    "DEFAULT": OperatorConfig("replace", {"new_value": "XXXX"})
                },
            )
            sanitized_text = anonymized.text
        else:
            sanitized_text = locally_scrubbed

        # Guardrails validator is a second validation layer. With on_fail
        # exception, detected PII raises; we validate the masked text instead.
        try:
            get_pii_guard().validate(sanitized_text)
        except Exception as exc:
            raise SafetyCheckError(
                "Guardrails DetectPII rejected the sanitized text. "
                "Workflow stopped to prevent accidental disclosure."
            ) from exc

        return {
            "pii_detected": pii_detected,
            "pii_entities": detected_entities,
            "sanitized_text": sanitized_text,
        }
    except SafetyCheckError:
        raise
    except Exception as exc:
        raise SafetyCheckError(
            f"Presidio/Guardrails PII validation failed; workflow stopped: {exc}"
        ) from exc


def check_input_safety(text: str) -> dict:
    """Detect and mask PII locally before moderation or any generation model."""
    pii = detect_and_mask_pii(text)
    if pii["pii_detected"]:
        return {
            "moderation_flagged": False,
            "moderation_categories": [],
            **pii,
        }

    moderation = run_openai_moderation(pii["sanitized_text"])
    if moderation["flagged"]:
        return {
            "moderation_flagged": True,
            "moderation_categories": moderation["categories"],
            **pii,
            "sanitized_text": "",
        }

    return {
        "moderation_flagged": False,
        "moderation_categories": [],
        **pii,
    }


def check_generated_output(text: str) -> dict:
    """PII-scan locally before moderation and downstream use/publishing."""
    pii = detect_and_mask_pii(text)
    moderation = run_openai_moderation(pii["sanitized_text"])
    return {
        "moderation_flagged": moderation["flagged"],
        "moderation_categories": moderation["categories"],
        **pii,
    }
