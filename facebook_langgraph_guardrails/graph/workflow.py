
from typing import TypedDict
import time

from langgraph.graph import StateGraph, START, END

#from agents.content_agents import researcher, writer, facebook_writer

from agents.researcher_agent import (
    researcher_agent as researcher
)

from agents.writer_agent import (
    writer_agent as writer
)

from agents.facebook_writer_agent import (
    facebook_writer_agent as facebook_writer
)
from safety.guards import check_input_safety, check_generated_output
from safety.injection import detect_prompt_injection
from app_state import RUNS, RUNS_LOCK
from monitoring.logger import log_event
from services.evaluation import evaluate_draft
from services.confidence_evaluator import evaluate_confidence
from agents.image_generator_agent import generate_post_image


class FacebookState(TypedDict, total=False):
    run_id: str
    topic: str
    sanitized_topic: str
    research: str
    article: str
    draft: str

    moderation_flagged: bool
    moderation_categories: list
    pii_detected: bool
    pii_entities: list

    publish_blocked: bool
    blocked_reason: str
    guardrail_status: str
    duplicate: dict

    quality_score: float
    quality_passed: bool
    quality_issues: list
    revision_count: int
    revision_instructions: str

    confidence: dict
    confidence_score: float
    confidence_decision: str

    auto_approved: bool
    human_approval_required: bool

    user_id: str
    session_memory: str
    persistent_memory: list
    image_path: str
    image_model: str
    image_latency_ms: float
    image_generation_status: str


def set_agent(run_id, name, status, detail):
    with RUNS_LOCK:
        if run_id in RUNS:
            RUNS[run_id]["agents"][name].update(
                status=status,
                detail=detail
            )


# --------------------------------------------------
# 1. INPUT SAFETY
# --------------------------------------------------

def input_guard(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "input_guard",
        "running",
        "Prompt-injection, moderation and PII checks"
    )

    injection = detect_prompt_injection(s.get("topic", ""))

    if injection["flagged"]:
        set_agent(
            rid,
            "input_guard",
            "blocked",
            "Potential prompt injection detected"
        )

        return {
            "publish_blocked": True,
            "blocked_reason": "Potential prompt injection detected in the input.",
            "guardrail_status": "BLOCKED_PROMPT_INJECTION"
        }

    result = check_input_safety(s.get("topic", ""))

    if result["pii_detected"]:
        entities = ", ".join(result["pii_entities"]) or "personal information"
        set_agent(
            rid,
            "input_guard",
            "blocked",
            f"PII detected locally before model calls ({entities})"
        )

        return {
            "sanitized_topic": result["sanitized_text"],
            "pii_detected": True,
            "pii_entities": result["pii_entities"],
            "moderation_flagged": False,
            "publish_blocked": True,
            "blocked_reason": (
                f"Personal information was detected in the prompt ({entities}). "
                "Remove it and try again; no AI generation model was called."
            ),
            "guardrail_status": "BLOCKED_INPUT_PII"
        }

    if result["moderation_flagged"]:
        set_agent(
            rid,
            "input_guard",
            "blocked",
            "Moderation flagged input"
        )

        return {
            "moderation_flagged": True,
            "moderation_categories": result["moderation_categories"],
            "publish_blocked": True,
            "blocked_reason": "Input moderation flagged this prompt.",
            "guardrail_status": "BLOCKED_INPUT_MODERATION"
        }

    set_agent(
        rid,
        "input_guard",
        "completed",
        "Local PII, injection and moderation checks passed"
    )

    return {
        "sanitized_topic": result["sanitized_text"],
        "pii_detected": result["pii_detected"],
        "pii_entities": result["pii_entities"],
        "moderation_flagged": False,
        "publish_blocked": False,
        "guardrail_status": "INPUT_PASSED"
    }


def route_input(s):
    if s.get("publish_blocked") or not s.get("sanitized_topic"):
        return "stop"

    return "duplicate_check"


# --------------------------------------------------
# 2. INITIAL TOPIC DUPLICATE DETECTION
# --------------------------------------------------

def duplicate_check(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "rag_check",
        "running",
        "Searching PostgreSQL pgvector"
    )

    try:
        from services.vector_store import check_duplicate_post

        result = check_duplicate_post(
            s["sanitized_topic"],
            run_id=rid
        )

    except Exception as exc:
        import os

        if os.getenv("RAG_ENABLED", "true").lower() == "true":
            set_agent(
                rid,
                "rag_check",
                "failed",
                str(exc)
            )

            return {
                "publish_blocked": True,
                "blocked_reason": (
                    f"RAG duplicate check unavailable; workflow stopped: {exc}"
                ),
                "guardrail_status": "RAG_UNAVAILABLE"
            }

        result = {
            "is_duplicate": False,
            "matches": [],
            "top_matches": [],
            "threshold": 0
        }

    if result["is_duplicate"]:
        set_agent(
            rid,
            "rag_check",
            "blocked",
            "Similar published post found"
        )

        return {
            "duplicate": result,
            "publish_blocked": True,
            "blocked_reason": (
                "A semantically similar published post already exists."
            ),
            "guardrail_status": "BLOCKED_DUPLICATE"
        }

    set_agent(
        rid,
        "rag_check",
        "completed",
        "No duplicate above configured threshold"
    )

    return {"duplicate": result}


def route_duplicate(s):
    return "stop" if s.get("publish_blocked") else "researcher"


# --------------------------------------------------
# 3. OUTPUT SAFETY HELPER
# --------------------------------------------------

def guard_output(name, key, text):
    result = check_generated_output(text)
    injection = detect_prompt_injection(text)

    blocked = (
        result["moderation_flagged"]
        or result["pii_detected"]
        or injection["flagged"]
    )

    return result, blocked, injection


# --------------------------------------------------
# 4. RESEARCH SAFETY
# --------------------------------------------------

def research_guard(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "research_guard",
        "running",
        "Moderation, PII and injection scan"
    )

    r, blocked, injection = guard_output(
        "research_guard",
        "research",
        s.get("research", "")
    )

    if blocked:
        set_agent(
            rid,
            "research_guard",
            "blocked",
            "Unsafe research output blocked"
        )

        return {
            "research": r["sanitized_text"],
            "publish_blocked": True,
            "blocked_reason": "Research output failed safety checks.",
            "guardrail_status": "BLOCKED_RESEARCH"
        }

    set_agent(
        rid,
        "research_guard",
        "completed",
        "Research passed safety checks"
    )

    return {"research": r["sanitized_text"]}


def route_research(s):
    return "stop" if s.get("publish_blocked") else "writer"


# --------------------------------------------------
# 5. ARTICLE SAFETY
# --------------------------------------------------

def article_guard(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "article_guard",
        "running",
        "Moderation, PII and injection scan"
    )

    r, blocked, injection = guard_output(
        "article_guard",
        "article",
        s.get("article", "")
    )

    if blocked:
        set_agent(
            rid,
            "article_guard",
            "blocked",
            "Unsafe article blocked"
        )

        return {
            "article": r["sanitized_text"],
            "publish_blocked": True,
            "blocked_reason": "Article failed safety checks.",
            "guardrail_status": "BLOCKED_ARTICLE"
        }

    set_agent(
        rid,
        "article_guard",
        "completed",
        "Article passed safety checks"
    )

    return {"article": r["sanitized_text"]}


def route_article(s):
    return "stop" if s.get("publish_blocked") else "facebook_writer"


# --------------------------------------------------
# 6. FACEBOOK DRAFT SAFETY
# --------------------------------------------------

def draft_guard(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "draft_guard",
        "running",
        "Final moderation, PII and injection scan"
    )

    r, blocked, injection = guard_output(
        "draft_guard",
        "draft",
        s.get("draft", "")
    )

    if blocked:
        set_agent(
            rid,
            "draft_guard",
            "blocked",
            "Draft blocked"
        )

        return {
            "draft": r["sanitized_text"],
            "publish_blocked": True,
            "blocked_reason": "Facebook draft failed safety checks.",
            "guardrail_status": "BLOCKED_DRAFT"
        }

    # Duplicate detection is intentionally performed once,
    # against the original user topic before research.

    set_agent(
        rid,
        "draft_guard",
        "completed",
        "Draft passed moderation, PII and injection checks"
    )

    set_agent(
        rid,
        "facebook_writer",
        "completed",
        "Draft ready for evaluation"
    )

    return {
        "draft": r["sanitized_text"],
        "publish_blocked": False,
        "guardrail_status": "PASSED"
    }


# --------------------------------------------------
# 7. QUALITY EVALUATOR + HUMAN REVIEW
# --------------------------------------------------

def evaluator_node(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "evaluator",
        "running",
        "Checking source grounding, clarity and Facebook quality"
    )

    result = evaluate_draft(
        rid,
        s.get("draft", ""),
        s.get("article", "")
    )

    count = int(s.get("revision_count", 0))

    passed = (
        bool(result["passed"])
        and float(result["score"]) >= 0.72
    )

    # Quality failed: request another bounded revision.
    if not passed and count < 2:

        set_agent(
            rid,
            "evaluator",
            "running",
            (
                f"Quality score {result['score']:.2f}; "
                f"requesting revision {count + 1}/2"
            )
        )

        return {
            "quality_score": result["score"],
            "quality_passed": False,
            "quality_issues": result["issues"],
            "revision_instructions": result["revision_instructions"],
            "revision_count": count + 1,
            "human_approval_required": False,
            "auto_approved": False
        }

    # Quality passed: continue to confidence evaluator.
    if passed:

        set_agent(
            rid,
            "evaluator",
            "completed",
            f"Quality passed - score {result['score']:.2f}"
        )

        return {
            "quality_score": result["score"],
            "quality_passed": True,
            "quality_issues": result["issues"],
            "publish_blocked": False,
            "human_approval_required": False
        }

    # Maximum revisions exhausted:
    # Do not publish automatically.
    # Send the draft to a human reviewer.
    set_agent(
        rid,
        "evaluator",
        "completed",
        "Quality threshold not met. Sent for human review."
    )

    return {
        "quality_score": result["score"],
        "quality_passed": False,
        "quality_issues": result["issues"],
        "revision_instructions": result["revision_instructions"],
        "revision_count": count,
        "publish_blocked": False,
        "auto_approved": False,
        "human_approval_required": True,
        "blocked_reason": (
            "Quality threshold not met after maximum revisions. "
            "Human approval required."
        ),
        "guardrail_status": "HUMAN_REVIEW_REQUIRED"
    }


def route_evaluator(s):
    if s.get("publish_blocked"):
        return "stop"

    if s.get("quality_passed"):
        return "done"

    if s.get("human_approval_required"):
        return "human_review"

    return "revise"


# --------------------------------------------------
# 8. CONFIDENCE EVALUATOR
# --------------------------------------------------

def confidence_node(s):
    rid = s["run_id"]

    set_agent(
        rid,
        "confidence_evaluator",
        "running",
        "Scoring relevance, factual grounding, quality, Facebook fit and safety"
    )

    result = evaluate_confidence(
        rid,
        s.get("sanitized_topic", ""),
        s.get("article", ""),
        s.get("draft", "")
    )

    decision = result["decision"]

    set_agent(
        rid,
        "confidence_evaluator",
        "completed",
        f"Confidence {result['confidence_score']:.2f}% - {decision}"
    )

    return {
        "confidence": result,
        "confidence_score": result["confidence_score"],
        "confidence_decision": decision,
        "auto_approved": decision == "AUTO_APPROVE",
        "human_approval_required": decision == "HUMAN_REVIEW",
        "publish_blocked": decision == "BLOCK",
        "blocked_reason": (
            "Confidence evaluator safety hard-gate failed."
            if decision == "BLOCK"
            else ""
        )
    }


def route_confidence(s):
    return "stop" if s.get("publish_blocked") else "done"


def image_generation_node(s):
    rid = s["run_id"]
    set_agent(rid, "image_generator", "running", "Creating a post image for approval")
    try:
        result = generate_post_image(
            run_id=rid,
            topic=s.get("sanitized_topic", ""),
            caption=s.get("draft", ""),
            user_id=s.get("user_id", ""),
        )
    except Exception as exc:
        set_agent(
            rid,
            "image_generator",
            "failed",
            f"Image request failed ({type(exc).__name__}); check model access, API quota and settings.",
        )
        log_event("image_generation_failed", run_id=rid, error_type=type(exc).__name__)
        return {
            "image_generation_status": "failed",
            "publish_blocked": True,
            "blocked_reason": "A post image could not be generated. The draft was not sent for approval or publishing.",
            "human_approval_required": False,
            "auto_approved": False,
        }
    return {**result, "image_generation_status": "completed", "publish_blocked": False}


# --------------------------------------------------
# 9. NODE TIMING AND LOGGING
# --------------------------------------------------

def timed_node(name, fn):

    def wrapped(state):
        started = time.perf_counter()
        rid = state.get("run_id")

        if name in (
            "researcher",
            "writer",
            "facebook_writer",
            "evaluator",
            "confidence_evaluator",
            "image_generator"
        ):
            set_agent(
                rid,
                name,
                "running",
                f"{name} executing"
            )

        try:
            result = fn(state)

            if (
                name in ("researcher", "writer", "facebook_writer", "image_generator")
                and not result.get("publish_blocked")
            ):
                set_agent(
                    rid,
                    name,
                    "completed",
                    f"{name} completed"
                )

            return result

        finally:
            elapsed = round(
                (time.perf_counter() - started) * 1000,
                2
            )

            with RUNS_LOCK:
                if rid in RUNS:
                    RUNS[rid].setdefault(
                        "node_timings",
                        []
                    ).append({
                        "node": name,
                        "latency_ms": elapsed
                    })

            log_event(
                "node_timing",
                run_id=rid,
                node=name,
                latency_ms=elapsed
            )

    return wrapped


# --------------------------------------------------
# 10. LANGGRAPH CONSTRUCTION
# --------------------------------------------------

def build_graph(checkpointer=None):

    g = StateGraph(FacebookState)

    nodes = [
        ("input_guard", input_guard),
        ("duplicate_check", duplicate_check),
        ("researcher", researcher),
        ("research_guard", research_guard),
        ("writer", writer),
        ("article_guard", article_guard),
        ("facebook_writer", facebook_writer),
        ("draft_guard", draft_guard),
        ("evaluator", evaluator_node),
        ("confidence_evaluator", confidence_node),
        ("image_generator", image_generation_node)
    ]

    for name, fn in nodes:
        g.add_node(
            name,
            timed_node(name, fn)
        )

    g.add_edge(START, "input_guard")

    g.add_conditional_edges(
        "input_guard",
        route_input,
        {
            "stop": END,
            "duplicate_check": "duplicate_check"
        }
    )

    g.add_conditional_edges(
        "duplicate_check",
        route_duplicate,
        {
            "stop": END,
            "researcher": "researcher"
        }
    )

    g.add_edge("researcher", "research_guard")

    g.add_conditional_edges(
        "research_guard",
        route_research,
        {
            "stop": END,
            "writer": "writer"
        }
    )

    g.add_edge("writer", "article_guard")

    g.add_conditional_edges(
        "article_guard",
        route_article,
        {
            "stop": END,
            "facebook_writer": "facebook_writer"
        }
    )

    g.add_edge("facebook_writer", "draft_guard")

    g.add_conditional_edges(
        "draft_guard",
        lambda s: (
            "stop"
            if s.get("publish_blocked")
            else "evaluate"
        ),
        {
            "stop": END,
            "evaluate": "evaluator"
        }
    )

    # Quality evaluator routing:
    # Passed -> confidence evaluator
    # Failed -> Facebook writer for revision
    # Exhausted revisions -> human review
    g.add_conditional_edges(
        "evaluator",
        route_evaluator,
        {
            "stop": END,
            "done": "confidence_evaluator",
            "revise": "facebook_writer",
            "human_review": "image_generator"
        }
    )

    g.add_conditional_edges(
        "confidence_evaluator",
        route_confidence,
        {
            "stop": END,
            "done": "image_generator"
        }
    )

    g.add_edge("image_generator", END)

    return g.compile(checkpointer=checkpointer)


# --------------------------------------------------
# 11. POSTGRESQL LANGGRAPH CHECKPOINT
# --------------------------------------------------

from langgraph.checkpoint.postgres import PostgresSaver
from services.database import get_pool

_checkpoint_pool = get_pool()

_checkpointer = PostgresSaver(_checkpoint_pool)
_checkpointer.setup()

facebook_graph = build_graph(_checkpointer)
