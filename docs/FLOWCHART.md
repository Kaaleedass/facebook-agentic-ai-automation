# Facebook AI Content Automation — Complete Project Workflow

> **One complete landscape flowchart.** Read from left to right. In VS Code, open this file and press `Ctrl+Shift+V` to preview the Mermaid diagram.

```mermaid
flowchart LR
    U([User opens dashboard]) --> L[Login and session validation]
    L --> T[Enter topic / content request]
    T --> API[Flask API: validate input and rate limit]
    API --> RUN[Create run ID and start workflow]
    RUN --> PF[Local PII preflight before graph tracing]
    PF -- PII found --> STOP[Stop and audit reason]
    PF -- No PII --> MEM[Load conversation and persistent memory]

    subgraph LG[LANGGRAPH CONTENT WORKFLOW]
      direction LR
      IG[Input Guard: local PII, injection, moderation checks] --> IS{Input safe?}
      IS -- No --> STOP[Stop and audit reason]
      IS -- Yes --> EMB[Create embedding from user topic]
      EMB --> VDB[(PostgreSQL + pgvector: confirmed published posts)]
      VDB --> RERANK[Rank similar published topics]
      RERANK --> DUP{Duplicate topic found?}
      DUP -- Yes --> DUPMSG[Immediately show already-published message and matching post]
      DUPMSG --> NEWTOPIC([Ask user to enter another topic])
      DUP -- No --> RES[Research Agent: two parallel research tasks]
      RES --> RG[Research Guard: moderation, PII, injection]
      RG --> RGS{Research safe?}
      RGS -- No --> STOP
      RGS -- Yes --> WR[Writer Agent: structured article]
      WR --> AG[Article Guard: moderation, PII, injection]
      AG --> AGS{Article safe?}
      AGS -- No --> STOP
      AGS -- Yes --> FB[Facebook Writer: generate caption]
      FB --> DG[Draft Guard: moderation, PII, injection only]
      DG --> DGS{Draft safe?}
      DGS -- No --> STOP
      DGS -- Yes --> QE[Quality Evaluator: score against source]
      QE --> Q{Quality score >= 0.72?}
      Q -- No --> REV{Revision attempts left? Max 2}
      REV -- Yes --> FB
      REV -- No --> STOP
      Q -- Yes --> CE[Confidence Evaluator: weighted score]
      CE --> C{Confidence >= 40% and hard gates pass?}
    end

    MEM --> IG
    C -- Yes --> AUTO[Auto-approval]
    C -- No --> HUMAN[Human reviews draft]
    HUMAN --> HD{Human decision?}
    HD -- Reject --> REJECT[Stop and audit rejection]
    HD -- Edit --> EDIT[Edit draft, then approve]
    HD -- Approve --> HAPP[Record explicit approval]

    AUTO --> GATE[Publishing Gateway]
    EDIT --> GATE
    HAPP --> GATE
    GATE --> AUTH[Check authenticated role and ownership]
    AUTH --> FINAL[Final injection, moderation and PII checks]
    FINAL --> SAFE{Final safety checks pass?}
    SAFE -- No --> BLOCK[Block publish and audit]
    SAFE -- Yes --> IDEM[Reserve idempotency key: prevent repeated API operation]
    IDEM --> FBAPI[Facebook Graph API: publish Page post]
    FBAPI --> OK{Facebook confirms success?}
    OK -- No --> FAIL[Record failed / uncertain result; reconcile before retry]
    OK -- Yes --> SAVE[Save confirmed published post embedding to pgvector]
    SAVE --> AUDIT[Record publish audit and update dashboard]
    AUDIT --> DONE([Facebook post published])

    subgraph SHARED[SHARED SERVICES]
      direction TB
      SQLITE[SQLite: conversation memory, session summary, persistent memory, audit, idempotency]
      CHECKPOINT[LangGraph SQLite checkpoints]
      MCP[MCP / FastMCP: semantic search and post history only]
      OBS[Observability: structured logs, LangSmith traces, tokens, estimated cost, latency]
      REL[Reliability: transient retries, circuit breaker, rate limits]
      SEC[Security: login, CSRF, security headers, input/output guards]
    end
    SQLITE -. load / save .-> MEM
    SQLITE -. audit / idempotency .-> AUDIT
    CHECKPOINT -. save workflow state .-> LG
    MCP -. read-only search/history .-> VDB
    OBS -. trace and measure .-> LG
    OBS -. publish metrics .-> FBAPI
    REL -. protect transient calls .-> LG
    SEC -. protect requests .-> API
    SEC -. protect publishing .-> GATE

    classDef user fill:#e8f1ff,stroke:#356ac3,color:#142b4d,stroke-width:1.5px;
    classDef decision fill:#fff4d6,stroke:#c28a16,color:#5b3b00;
    classDef storage fill:#e7f6ed,stroke:#27834b,color:#123d25;
    classDef stop fill:#fde8e7,stroke:#c2413b,color:#641b18;
    classDef success fill:#dff5e5,stroke:#23834a,color:#123d25,stroke-width:2px;
    class U,DONE,NEWTOPIC user;
    class VDB,SQLITE,CHECKPOINT storage;
    class IS,DUP,RGS,AGS,DGS,Q,REV,C,HD,SAFE,OK decision;
    class STOP,DUPMSG,REJECT,BLOCK,FAIL stop;
    class SAVE,AUDIT success;
```

## Duplicate detection — exactly one place

Duplicate detection runs **once**, immediately after input safety validation and before research:

1. Take the user's submitted topic (after input sanitization).
2. Generate its embedding.
3. Search confirmed published-post embeddings in PostgreSQL/pgvector.
4. Rerank similar candidates and compare against the configured similarity threshold.
5. If a duplicate is found, stop immediately and show the user that a similar topic was already published, including the matching post details where available.
6. If no duplicate is found, continue to research and content generation.

There is **no duplicate-topic or duplicate-caption check** during research, article generation, draft review, confidence evaluation, human approval, or publishing. The MCP server does not expose a duplicate-check tool; it retains semantic search and post-history tools only.

The application still uses a **publish idempotency key**. This is not duplicate detection: it prevents the same publish operation from being submitted repeatedly after a timeout or double-click.

## Quality and confidence decisions

- **Quality evaluator:** checks the generated Facebook caption against the supplied article/source. Minimum score is `0.72`. It can request up to two caption revisions; if the draft still fails, the workflow stops.
- **Confidence evaluator:** scores relevance (25%), factual consistency (30%), content quality (20%), Facebook suitability (15%), and safety (10%). Python calculates the weighted score from structured evaluator output.
- **Confidence 40% or higher:** auto-approval route, then publishing gateway.
- **Confidence below 40%:** human review. The reviewer can edit and approve, approve, or reject.
- When a draft needs human review, the app automatically emails the exact draft. The reviewer can publish directly in the dashboard or approve from the one-time email link; the dashboard can resend the email.
- **Hard gates:** unsafe output must never auto-publish, regardless of the weighted score. Factual consistency below 40 routes to human review.
- The confidence score is a routing signal, not a calibrated probability that the post is true. Calibrate it against manually reviewed examples before enabling automatic publishing.

## Publishing and persistence

Both auto-approved and human-approved posts pass through authentication/authorization, final prompt-injection checks, moderation, and PII checks. The system then reserves an idempotency key and calls the Facebook Graph API. Only after Facebook confirms success does it save the published post embedding to pgvector and record the publish audit.

## Architecture notes

- Flask handles login, dashboard APIs, rate limits, human review, and publishing endpoints.
- LangGraph handles input validation, the one initial topic duplicate check, parallel research, writing, safety checks, quality evaluation, and confidence routing. It does not call Facebook publishing directly.
- PostgreSQL + pgvector stores embeddings of confirmed published posts and supports the initial topic similarity check.
- SQLite stores conversation/session/persistent memory, audit events, and idempotency records. LangGraph checkpoints use a separate SQLite database.
- MCP / FastMCP exposes semantic search and post history, not duplicate detection or publishing.
- The dashboard polls run status. Active run state is held in memory; process-restart recovery of active runs is not implemented.
- External integrations (OpenAI, PostgreSQL/pgvector, LangSmith, MCP clients, and Facebook) require credentials and live staging tests. Do not treat successful unit tests as proof that those external services are connected.

## Windows setup quick start

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Follow `README.md` for PostgreSQL/pgvector initialization, environment configuration, and local startup. Keep `AUTO_PUBLISH_ENABLED=false` until evaluator calibration and end-to-end tests on a non-production Facebook Page are complete.
