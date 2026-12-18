# Facebook AI Post Agent — End-to-End Flowchart

This document describes the end-to-end workflow for the Facebook AI Post Agent built with LangGraph, RAG, PostgreSQL/pgvector, MCP, and the Facebook Graph API.

## 1. Complete workflow

```mermaid
flowchart TD
    START([Start]) --> LOGIN["User opens Flask dashboard and logs in"]
    LOGIN --> AUTH{"Login valid?"}
    AUTH -->|No| LOGIN_FAIL["Reject login and record security event"]
    LOGIN_FAIL --> END_FAIL([End])
    AUTH -->|Yes| RATE["Apply IP and route rate limits"]
    RATE --> INPUT["Submit topic or record voice input"]
    INPUT --> TRANSCRIBE{"Voice input?"}
    TRANSCRIBE -->|Yes| STT["Transcribe audio with configured OpenAI transcription model"]
    TRANSCRIBE -->|No| SANITIZE["Prepare submitted topic"]
    STT --> SANITIZE
    SANITIZE --> PII["Local input PII screening"]
    PII --> PII_OK{"PII screening passed?"}
    PII_OK -->|No| PII_STOP["Stop workflow; do not send prompt to research"]
    PII_STOP --> END_BLOCK([Blocked])
    PII_OK -->|Yes| INJECTION["Prompt-injection screening and moderation"]
    INJECTION --> INPUT_SAFE{"Input safety checks passed?"}
    INPUT_SAFE -->|No| INPUT_STOP["Stop workflow and record safety outcome"]
    INPUT_STOP --> END_BLOCK
    INPUT_SAFE --> DUP["Search confirmed published posts in PostgreSQL + pgvector"]
    DUP --> RERANK["Cosine-similarity candidates + local lexical reranking"]
    RERANK --> DUP_FOUND{"Similar published post found?"}
    DUP_FOUND -->|Yes| DUP_STOP["Stop; show matching post in dashboard"]
    DUP_STOP --> END_DUP([Duplicate stopped])
    DUP_FOUND -->|No| RESEARCH["Run two bounded independent research tasks in parallel"]
    RESEARCH --> RESEARCH_GATE{"Research safety gate passed?"}
    RESEARCH_GATE -->|No| RESEARCH_STOP["Stop unsafe or invalid research"]
    RESEARCH_STOP --> END_BLOCK
    RESEARCH_GATE -->|Yes| ARTICLE["Generate structured article output"]
    ARTICLE --> PYDANTIC["Validate article with Pydantic schema"]
    PYDANTIC --> ARTICLE_GATE{"Article safety gate passed?"}
    ARTICLE_GATE -->|No| ARTICLE_STOP["Stop article generation path"]
    ARTICLE_STOP --> END_BLOCK
    ARTICLE_GATE -->|Yes| FB_DRAFT["Generate Facebook post draft"]
    FB_DRAFT --> DRAFT_GATE{"Draft safety and duplicate gate passed?"}
    DRAFT_GATE -->|No| DRAFT_STOP["Stop draft path"]
    DRAFT_STOP --> END_BLOCK
    DRAFT_GATE -->|Yes| QUALITY["Evaluate clarity, relevance and consistency with supplied research"]
    QUALITY --> QUALITY_OK{"Quality evaluator passed?"}
    QUALITY_OK -->|No| RETRIES{"Revision attempts remaining? (maximum 2)"}
    RETRIES -->|Yes| REVISE["Revise draft"]
    REVISE --> QUALITY
    RETRIES -->|No| QUALITY_STOP["Stop or route for human attention"]
    QUALITY_STOP --> END_REVIEW([Needs attention])
    QUALITY_OK -->|Yes| CONFIDENCE["LLM confidence evaluator scores five dimensions"]
    CONFIDENCE --> WEIGHT["Calculate weighted confidence score"]
    WEIGHT --> HARD_GATES{"Hard gates passed?"}
    HARD_GATES -->|No| HUMAN["Route to authenticated human review"]
    HARD_GATES -->|Yes| SCORE{"Weighted score >= 40?"}
    SCORE -->|Yes| AUTO_APPROVE["Mark draft auto-approved"]
    SCORE -->|No| HUMAN
    HUMAN --> EMAIL["Email exact draft to configured reviewer"]
    EMAIL --> REVIEW["Reviewer opens one-time approval link or dashboard"]
    REVIEW --> REVIEW_DECISION{"Human approves?"}
    REVIEW_DECISION -->|No| REJECT["Record rejection and stop"]
    REJECT --> END_REJECT([Rejected])
    REVIEW_DECISION -->|Yes| HUMAN_APPROVE["Record human approval"]
    AUTO_APPROVE --> AUTO_SETTING{"AUTO_PUBLISH_ENABLED = true?"}
    AUTO_SETTING -->|No| DASHBOARD["Keep approved draft available in dashboard"]
    DASHBOARD --> MANUAL_ACTION{"Authorized user chooses publish?"}
    MANUAL_ACTION -->|No| END_DRAFT([Approved draft retained])
    MANUAL_ACTION -->|Yes| FINAL_AUTH["Begin final publishing authorization"]
    AUTO_SETTING -->|Yes| FINAL_AUTH
    HUMAN_APPROVE --> FINAL_AUTH
    FINAL_AUTH --> FINAL_CHECKS["Recheck authorization, PII, prompt injection, moderation, duplicate status and idempotency"]
    FINAL_CHECKS --> FINAL_OK{"All final checks passed?"}
    FINAL_OK -->|No| PUBLISH_BLOCK["Block publishing and record audit event"]
    PUBLISH_BLOCK --> END_BLOCK
    FINAL_OK -->|Yes| RESERVE["Reserve publish action using durable idempotency key"]
    RESERVE --> GRAPH_API["Publish through Facebook Graph API"]
    GRAPH_API --> API_RESULT{"Facebook API confirms success?"}
    API_RESULT -->|No / ambiguous timeout| RECONCILE["Record failure or ambiguous result; reconcile Page history before manual retry"]
    RECONCILE --> END_RECON([Reconciliation required])
    API_RESULT -->|Yes| VECTOR["Persist published post vector in PostgreSQL/pgvector"]
    VECTOR --> AUDIT["Write durable audit event"]
    AUDIT --> DONE([Published successfully])
```

## 2. Confidence evaluation and approval logic

The confidence evaluator scores the draft on a 0–100 scale across five dimensions:

| Dimension | Weight |
|---|---:|
| Relevance | 25% |
| Factual consistency / grounding | 30% |
| Content quality | 20% |
| Facebook suitability | 15% |
| Safety | 10% |

The weighted score is a routing score. It is **not** a statistically calibrated probability that the content is true.

```mermaid
flowchart TD
    A["Quality evaluator passes"] --> B["LLM judge returns five dimension scores"]
    B --> C["Python computes weighted score"]
    C --> D{"Safety score = 100?"}
    D -->|No| BLOCK["Block automatic approval"]
    D -->|Yes| E{"Factual consistency score >= 40?"}
    E -->|No| HUMAN["Require authenticated human review"]
    E -->|Yes| F{"Weighted score >= 40?"}
    F -->|Yes| AUTO["Auto-approve draft"]
    F -->|No| HUMAN
    BLOCK --> HUMAN
```

Invalid evaluator output fails closed to human review. The application applies hard gates in Python rather than relying only on the LLM's decision.

## 3. Final publishing safeguards

Automatic approval and external publishing are separate decisions. `AUTO_PUBLISH_ENABLED=false` is the safe default.

```mermaid
flowchart TD
    A["Auto-approved or human-approved draft"] --> B{"Publishing path"}
    B -->|Automatic| C{"AUTO_PUBLISH_ENABLED?"}
    C -->|False| D["Leave draft in dashboard for normal publish action"]
    C -->|True| E["Final authorization"]
    B -->|Human approval| E
    D --> F{"Authorized dashboard publish action?"}
    F -->|No| G([Draft remains unpublished])
    F -->|Yes| E
    E --> H["Final PII and prompt-injection checks"]
    H --> I["Moderation and duplicate checks"]
    I --> J["Durable idempotency reservation"]
    J --> K["Facebook Graph API"]
    K --> L{"Confirmed success?"}
    L -->|Yes| M["Persist post vector and audit event"]
    L -->|No / timeout ambiguous| N["Reconcile Facebook Page history before retry"]
```

Publishing is deliberately not automatically retried after an ambiguous Facebook timeout. Facebook may have accepted the post even if the client did not receive a successful response. Check Page history before attempting a manual retry.

## 4. RAG duplicate-detection path

Duplicate detection runs once, immediately after input safety validation. It uses the submitted topic and confirmed published posts.

```mermaid
flowchart TD
    A["Input safety validation passed"] --> B["Embed submitted topic"]
    B --> C["Retrieve candidate published posts from PostgreSQL/pgvector"]
    C --> D["Cosine similarity ranking"]
    D --> E["Local lexical reranking"]
    E --> F{"Duplicate threshold indicates a match?"}
    F -->|Yes| G["Show matching post and stop workflow"]
    F -->|No| H["Continue to parallel research"]
```

The importer indexes Facebook Page posts at post level. Short social posts are treated as atomic records; paragraph-aware chunking is available for longer articles/documents. Calibrate `RAG_DUPLICATE_THRESHOLD` using labeled duplicate and non-duplicate examples.

No additional duplicate checks are performed against generated research, articles, captions, or publish endpoints during the generation stage. Final publishing still performs its separate safety and duplicate safeguards.

## 5. MCP boundary

The MCP server exposes restricted read/search capabilities. It does not expose duplicate detection or Facebook publishing.

```mermaid
flowchart LR
    APP["Facebook AI Post Agent"] --> MCP["MCP Server"]
    MCP --> POLICY["Tool allow-list and role policy"]
    POLICY --> SEARCH["Semantic search"]
    POLICY --> HISTORY["Published post history"]
    SEARCH --> DB[("PostgreSQL + pgvector")]
    HISTORY --> DB
    MCP -. "No arbitrary SQL tool" .-> DENY["Not exposed"]
    MCP -. "No Facebook publish tool" .-> DENY
```

`MCP_ROLE=viewer` configures read-only access. The role is an environment-level setting for the local MCP process, not a per-user OAuth identity.

## 6. Persistence and observability

```mermaid
flowchart TD
    RUN["Workflow run"] --> CHECKPOINT["LangGraph SQLite checkpoints keyed by thread_id"]
    RUN --> CACHE["In-memory active dashboard run cache"]
    RUN --> MEMORY["Conversation and session memory"]
    RUN --> AUDIT["Durable audit events in app_state.sqlite3"]
    RUN --> METRICS["Token, estimated cost, API-call and latency metrics"]
    RUN --> LOGS["Rotating JSONL application logs"]
    RUN --> TRACE["Optional LangSmith tracing"]
    PUBLISH["Successful Facebook publish"] --> VECTOR["Published post vector in PostgreSQL/pgvector"]
    PUBLISH --> AUDIT
```

The active dashboard run cache is in memory. Checkpoints are durable, but this release does not include a background recovery worker that reconstructs the dashboard cache and resumes every interrupted run after a process crash.

LangSmith tracing can receive graph inputs and outputs. Do not send sensitive personal data to tracing unless permitted by the applicable data policy.

## 7. Important operational boundaries

- Research uses one live search followed by two bounded concurrent research tasks. If live search fails, the application can continue while marking research as unverified.
- The quality evaluator checks clarity, relevance, and consistency with supplied research. It is not independent fact verification.
- Prompt-injection screening is defense-in-depth and cannot guarantee detection of every attack.
- Publishing is an external side effect. Test with a non-production Facebook Page before enabling automatic publishing.
- For multi-worker deployment, use Redis-backed rate limiting and a distributed publish lock.
- Before public deployment, add appropriate identity management/SSO, HTTPS, secure cookie settings, reverse-proxy protections, secret rotation, backups, and a security review.
- Validate Facebook Page permissions, token expiry, Graph API version, and Meta app review requirements.
