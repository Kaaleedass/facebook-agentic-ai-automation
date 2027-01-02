# Facebook AI Post Agent — LangGraph + RAG + MCP + Production Foundations

This project creates and evaluates Facebook post drafts using LangGraph. Drafts with confidence of 40 or higher and passing hard gates are auto-approved; drafts below 40 require an authenticated human reviewer. Automatic Facebook publishing is separately controlled by `AUTO_PUBLISH_ENABLED`.

## Workflow

```text
Login + rate limit
  -> local input PII screen (PII prompts stop here) + injection screen + moderation
  -> PostgreSQL pgvector duplicate search + lexical reranking
  -> parallel research (2 bounded independent calls)
  -> research safety gate
  -> Pydantic-validated article output
  -> article safety gate
  -> Facebook draft generation
  -> draft safety + duplicate gate
  -> quality evaluator (max 2 revisions)
  -> weighted confidence evaluator (relevance 25%, factual grounding 30%, quality 20%, Facebook fit 15%, safety 10%)
  -> score >=40 + hard gates: auto-approval; otherwise human review
  -> final authorization + safety + duplicate + idempotency checks
  -> Facebook Graph API
  -> persist published post vector + durable audit event
```

## Folder structure

```text
facebook_agent_project/
  app.py                       # Flask routes, login, approval and publishing
  config.py                    # Model/RAG configuration
  app_state.py                 # Live in-memory dashboard run cache
  agents/content_agents.py     # Parallel researcher, writer and Facebook writer
  graph/workflow.py            # LangGraph nodes, conditional routing, checkpointing
  services/
    llm.py                      # LLM wrapper, token/cost/latency metrics, retries
    persistence.py              # 3-tier memory, audit events, publish idempotency
    schemas.py                  # Pydantic structured-output schemas
    evaluation.py               # Bounded draft quality/groundedness evaluator
    resilience.py               # Retry helper and circuit breaker
    tool_registry.py             # Tool allow-list and role permissions
    vector_store.py              # PostgreSQL + pgvector operations
    chunking.py                  # Paragraph-aware chunking for long content
    reranker.py                  # Local lexical reranking of vector candidates
  safety/                       # Prompt injection, moderation and PII guards
  monitoring/                    # Token/cost/latency metrics and JSONL logs
  mcp_server/server.py           # Restricted read/search MCP tools
  scripts/                       # pgvector setup and Facebook post import
  templates/                     # Dashboard and login pages
  tests/                         # Unit/smoke tests
  data/                          # SQLite memory, audit and checkpoint databases
  logs/                          # Rotating JSONL application logs
```

## Setup — Windows PowerShell

Use Python 3.12.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m spacy download en_core_web_sm
python -m guardrails_ai.detect_pii.post_install
Copy-Item .env.example .env
```

Configure `.env` before starting. Required settings include `OPENAI_API_KEY`, `FLASK_SECRET_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD` (or `ADMIN_PASSWORD_HASH`), and the PostgreSQL/Facebook settings needed for those features. Set a long random Flask secret and a strong admin password. Never commit `.env`.
The image-generation agent uses the same `OPENAI_API_KEY`. It defaults to `OPENAI_IMAGE_MODEL=gpt-image-2.6-flare` and a `1536x1024` JPEG. Set `OPENAI_IMAGE_MODEL`, `OPENAI_IMAGE_SIZE`, or `OPENAI_IMAGE_QUALITY` in `.env` if your OpenAI project uses different image settings. Each image is generated after post safety checks, shown in the dashboard and email approval page, and uploaded with the caption only after approval.

For a password hash, generate one locally with:

```powershell
python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash('replace-this-password'))"
```

Put the result in `ADMIN_PASSWORD_HASH` and leave `ADMIN_PASSWORD` empty.

## Database setup and Facebook post import

Configure `DATABASE_URL` or the `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, and `PGPASSWORD` variables. Ensure the PostgreSQL server has the pgvector extension installed.

```powershell
python -m scripts.setup_vector_db
python -m scripts.import_facebook_posts
```

The importer indexes the latest Page posts at post level. Facebook posts are normally short atomic records, so whole-post embeddings are the default. `services/chunking.py` is available for long articles/documents; it is intentionally not used to fragment short social posts. Candidate retrieval uses cosine similarity followed by a lightweight local lexical reranker. Calibrate `RAG_DUPLICATE_THRESHOLD` using labeled duplicate/non-duplicate examples.

## Docker image

The Docker image installs the app dependencies, the Presidio English model, and the Guardrails PII validator setup. Keep API keys and passwords in the local `.env` file; `.dockerignore` excludes it from the image build.

```powershell
docker compose build
docker compose up -d
docker compose logs -f app
```

Open `http://127.0.0.1:5000`. Compose starts PostgreSQL/pgvector and the app, and keeps database data and app logs in named volumes. The built image is tagged `facebook-langgraph-post-agent:latest`.

## Start the app and MCP server

Terminal 1:

```powershell
.\.venv\Scripts\Activate.ps1
python app.py
```

Open `http://127.0.0.1:5000` and sign in with the configured admin credentials.

The microphone button records up to 60 seconds and sends the recording to OpenAI for transcription. The transcript is added to the topic field; review it before starting the workflow. The default transcription model is `whisper-1` and can be changed with `OPENAI_TRANSCRIPTION_MODEL`. Microphone access requires localhost or HTTPS and browser permission. OpenAI has announced that `whisper-1` will be retired on February 26, 2027; set `OPENAI_TRANSCRIPTION_MODEL=gpt-transcribe` to switch to the recommended replacement.

Terminal 2:

```powershell
.\.venv\Scripts\Activate.ps1
python -m mcp_server.server
```

Duplicate detection runs exactly once: immediately after input safety validation, using the user-submitted topic against confirmed published posts in PostgreSQL/pgvector. If a similar post is found, the workflow stops before research and the dashboard reports the matching post. Generated research, articles, captions, and publish endpoints do not run additional duplicate checks. MCP exposes semantic search and post history only; it does not expose duplicate detection or Facebook publishing. Set `MCP_ROLE=viewer` for read-only access.

## Memory and persistence

- Conversation memory: stores the latest sanitized user prompt and generated draft per run.
- Session memory: stores a compact summary for the user's Facebook-content workflow.
- Persistent memory: admin-managed key/value preferences via `POST /api/memory`.
- LangGraph checkpoints: SQLite-backed `SqliteSaver` keyed by `thread_id`.
- Audit trail: durable login, workflow, approval/rejection, publish, and failure events in `data/app_state.sqlite3`.
- Publish idempotency: durable reservation keyed by run and draft hash prevents a second reservation for the same publish action.

The dashboard's active run cache remains in memory. Checkpoints are durable, but this release does not include a background recovery worker that automatically reconstructs the dashboard cache and resumes every interrupted run after a process crash. A future deployment should add a durable run registry and recovery scheduler.

## Structured output, evaluator and factuality limits

Research and article outputs are requested as JSON and validated with Pydantic models. The researcher performs one live search with OpenAI's `gpt-5-search-api`, then runs two bounded research tasks concurrently. It uses the same `OPENAI_API_KEY`; no Tavily or SerpAPI key is needed. The cited sources appear in the research notes in the dashboard. Set `RESEARCH_SEARCH_PROVIDER=none` to disable web search. The search model must be available to the OpenAI project, and web-search usage has separate API charges; configure `OPENAI_WEB_SEARCH_USD_PER_1K` if the current per-call rate differs. If live search fails, the app continues but marks the research as unverified. The evaluator scores clarity, relevance, and consistency with the supplied research/article source, and allows at most two revisions. This is a bounded quality/groundedness check, not independent fact verification.

## Confidence evaluation and publishing routes

After the quality evaluator passes, `services/confidence_evaluator.py` asks an LLM judge to score five dimensions from 0–100 and computes a weighted score: relevance 25%, factual consistency 30%, content quality 20%, Facebook suitability 15%, and safety 10%. Python applies hard gates: safety below 100 blocks; factual consistency below 40 requires human review; otherwise a weighted score of 40 or higher is auto-approved. Invalid evaluator output fails closed to human review.

When a draft needs human review, the app automatically emails the exact draft to `krish.paavai@gmail.com`. The dashboard also offers direct approval and publishing, or a resend action for the approval email. Direct approval publishes immediately. The recipient can review the draft on a one-time link and click **Approve and publish** to post it after the final safety checks. The link expires after 24 hours by default; set `EMAIL_APPROVAL_TTL_HOURS` to change that.

Email approval requires SMTP settings and a URL reachable by the email recipient. Add these to `.env` (use your mail provider's credentials; Gmail generally requires an app password):

```dotenv
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-sender@gmail.com
SMTP_PASSWORD=your-mail-app-password
SMTP_FROM_EMAIL=your-sender@gmail.com
SMTP_USE_TLS=true
SMTP_USE_SSL=false
EMAIL_APPROVAL_BASE_URL=https://your-app.example.com
EMAIL_APPROVAL_TTL_HOURS=24
```

## Scheduled posting

The dashboard's **Auto mode** stores a daily start time and a posts-per-day limit in PostgreSQL. Set `APP_TIMEZONE` to an IANA time zone if needed; it defaults to `Asia/Kolkata`. At the selected time, the app starts a random AI, agentic AI, data science, or technology topic and runs the full workflow. Scheduled drafts always require human approval and are emailed automatically. For multiple daily posts, each next draft starts only after the previous draft is approved and published. Rejecting a draft or a failed safety/workflow check pauses the remaining batch for that day. Keep the Flask app process running for the schedule to fire; stopping the process also stops the scheduler.

`AUTO_PUBLISH_ENABLED=false` is the safe default. When set to `true`, an evaluator-approved draft is published automatically after final authorization, prompt-injection, moderation, PII, duplicate and idempotency checks. If disabled, the draft is marked auto-approved but remains available for the dashboard's normal publish action. Automatic publishing is a real external side effect: calibrate the evaluator on a labeled set of human-reviewed examples, monitor false approvals, and test with a non-production Facebook Page before enabling it. The confidence score is a routing score, not a statistically calibrated probability that content is true.

## Resilience and limits

- LLM calls use up to three attempts with exponential backoff and a process-local circuit breaker.
- Flask-Limiter applies per-IP default limits and stricter run/publish limits.
- Publishing is deliberately not automatically retried: an ambiguous Facebook timeout can occur after Facebook accepted a post. Reconcile Page history before any manual retry.
- MCP tools have an allow-list and role policy; no arbitrary SQL or Facebook publish tool is exposed.
- `MCP_ROLE` is an environment-level role for the local MCP process, not per-user OAuth identity.
- The in-memory rate-limit backend is suitable for local development only. Use Redis for multi-worker deployments.

## Authentication and web security

This release includes one configured local login account, role-based route checks (`ADMIN_ROLE=admin|operator|viewer`), session cookies, CSRF token checks on session-authenticated mutating routes, one-time email approval tokens, and rate limits. It is not a multi-user identity-management system. Before public deployment, add a proper user store/SSO, secure cookie settings, HTTPS, reverse-proxy protections, secret rotation, backups, and security review. Keep the app bound to localhost unless those controls are configured.

## LangSmith, metrics and logs

Set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT`. Dashboard metrics include chat/embedding token usage, estimated cost, API call counts, and latency. Logs are written to `logs/app.jsonl` with rotation. Cost is an estimate using configured per-million-token prices; it is not an invoice and may omit moderation or other provider-side charges. LangSmith can receive graph inputs/outputs, so do not send sensitive personal data to tracing unless your organization's data policy permits it.

## Run tests

```powershell
pytest -q
python -m compileall -q .
```

## Production caveats

- Run end-to-end tests against a staging PostgreSQL/pgvector database, OpenAI key, LangSmith project and Facebook test Page before deployment.
- Prompt-injection detection is defense-in-depth and cannot guarantee detection of all attacks.
- The confidence evaluator is not a fact-checking engine and has no external source verification; it can only assess consistency with the supplied research material.
- Current authentication supports one configured account; it does not implement a multi-user directory.
- Recovery of interrupted jobs after a crash still needs a durable run registry/recovery worker.
- Configure Redis-backed rate limits and a distributed publish lock for multiple app workers.
- Validate Facebook Page permissions, token expiry, Graph API version and Meta app review requirements.


## Complete landscape workflow

See [`docs/FLOWCHART.md`](docs/FLOWCHART.md) for the single end-to-end landscape Mermaid flowchart, including confidence routing, automatic publishing, human review, and final publishing safeguards.


## Meta Ads approval option (paused creation)

The email approval page now offers two routes:

- **Normal Facebook Page Post** keeps the existing `publish_to_facebook` path.
- **Facebook Ads** creates a Page-engagement Campaign, Ad Set, Ad Creative and Ad through the Meta Marketing API. All delivery objects are created with `PAUSED` status. Selecting this option does not publish a normal Page post.

Add these values to the existing local `.env` file (never commit real tokens):

```dotenv
META_AD_ACCOUNT_ID=1817217349275406
FACEBOOK_PAGE_ID=170732189747551
META_ACCESS_TOKEN=your_meta_access_token
```

`META_ACCESS_TOKEN` must be authorized for the selected Ad Account with `ads_management` and must have access to the selected Facebook Page. The configured Page ID must be the Page you want shown in the ad. The campaign objective is Engagement (`OUTCOME_ENGAGEMENT`) with Post Engagement optimization. Audience defaults to India, ages 18–65, and Facebook Feed/Stories/Reels placements; the approval form allows country and age-range changes.

The approval form asks for daily budget (INR), duration (days), country and age range. Budget is sent to Meta in paise. Campaign, Ad Set and Ad are created as `PAUSED`; they are not activated automatically. The Ad Set end time is calculated from the creation timestamp, so if you wait a long time before manually activating the ad, the planned end date does not move.

Meta may reject creation if the token, app access level, Page/Ad Account permissions, billing setup, objective/targeting or account policy state is not eligible. A partial failure can leave one or more objects in Meta; those objects are created paused. Check Ads Manager before retrying.


Meta Ads token note: the integration first reads `META_ACCESS_TOKEN`. If it is not set, it can fall back to the existing `FACEBOOK_PAGE_ACCESS_TOKEN`. The selected token must still have Meta Marketing API `ads_management` permission and access to the configured Ad Account and Facebook Page. A token that only supports normal Page posting may not be authorized to create ads.
