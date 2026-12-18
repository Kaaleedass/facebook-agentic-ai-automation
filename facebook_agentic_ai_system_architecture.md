# Facebook LangGraph Guardrails --- Complete Interview Flow Guide

**Purpose:** A section-by-section visual guide for explaining the
Facebook Agentic AI project.

> **Accuracy note:** The charts below combine the project components
> discussed so far: Flask, LangGraph, OpenAI, RAG with
> PostgreSQL/pgvector, safety controls, LangSmith, and Docker Compose.
> The diagrams are an interview explanation of the architecture. Confirm
> exact node registrations, RAG retrieval calls, and guard placement in
> the source code before claiming every arrow is implemented exactly as
> drawn.

------------------------------------------------------------------------

# 1. Complete end-to-end architecture

``` mermaid
flowchart TD
    U(["USER"]) --> UI["Flask Dashboard"]
    UI --> API["Flask Backend / API"]
    API --> LG["LangGraph Workflow"]

    LG --> IN["Input Guard"]
    IN --> DUP["Duplicate Check"]
    DUP --> RES["Researcher Agent"]
    RES --> RG["Research Guard"]
    RG --> WR["Content Writer Agent"]
    WR --> AG["Article Guard"]
    AG --> FB["Facebook Writer Agent"]
    FB --> DG["Draft Guard"]
    DG --> EV["Evaluator Agent"]
    EV --> DEC{"Quality decision"}
    DEC -->|"Revise"| WR
    DEC -->|"Evaluation complete"| CONF["Confidence Evaluator"]
    CONF --> HUMAN["Human Review / Draft Review"]
    HUMAN --> OUT(["Final Draft"])

    subgraph RAG["RAG AND KNOWLEDGE RETRIEVAL"]
        Q["Query / Research Question"] --> EMB["Create Query Embedding"]
        EMB --> VEC[("pgvector Similarity Search")]
        VEC --> CTX["Retrieve Relevant Context"]
        CTX --> LLM["Provide Context to LLM"]
    end

    RES -.-> Q
    LLM -.-> RES
    WR -.-> Q
    LLM -.-> WR

    subgraph SAFE["SAFETY AND GUARDRAILS"]
        MOD["OpenAI Moderation"]
        GR["Guardrails AI"]
        PRES["Microsoft Presidio"]
        CUSTOM["Custom Aadhaar / PAN Recognizers"]
    end

    IN -.-> MOD
    RG -.-> GR
    AG -.-> PRES
    DG -.-> CUSTOM

    subgraph DATA["PERSISTENCE"]
        PG[("PostgreSQL")]
        MEM["Conversation / Session / Persistent Memory"]
        EMBSTORE["facebook_post_embeddings"]
        CK["LangGraph Checkpoints"]
        AUD["Audit Events"]
    end

    DUP <--> PG
    RES <--> PG
    WR <--> PG
    LG <--> CK
    PG --> MEM
    PG --> EMBSTORE
    PG --> AUD
    VEC <--> EMBSTORE

    subgraph OBS["OBSERVABILITY"]
        LS["LangSmith"]
        TRACE["Workflow and LLM Traces"]
        LS --> TRACE
    end
    LG -.-> LS

    subgraph DEPLOY["DOCKER COMPOSE DEPLOYMENT"]
        COM["Docker Compose"]
        APP["Flask App Container"]
        DB["PostgreSQL Container"]
        VOL[("Persistent Volume")]
        COM --> APP
        COM --> DB
        DB --> VOL
    end
    API -.-> APP
    PG -.-> DB

    classDef user fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef workflow fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef rag fill:#f3e8ff,stroke:#9333ea,color:#581c87,stroke-width:2px
    classDef safety fill:#ffedd5,stroke:#ea580c,color:#7c2d12,stroke-width:2px
    classDef data fill:#cffafe,stroke:#0891b2,color:#164e63,stroke-width:2px
    classDef obs fill:#fce7f3,stroke:#db2777,color:#831843,stroke-width:2px
    classDef deploy fill:#e5e7eb,stroke:#4b5563,color:#111827,stroke-width:2px

    class U,UI,API user
    class LG,IN,DUP,RES,RG,WR,AG,FB,DG,EV,DEC,CONF,HUMAN,OUT workflow
    class Q,EMB,VEC,CTX,LLM rag
    class MOD,GR,PRES,CUSTOM safety
    class PG,MEM,EMBSTORE,CK,AUD data
    class LS,TRACE obs
    class COM,APP,DB,VOL deploy
```

## How to introduce this chart

"My application accepts a topic through a Flask dashboard. Flask passes
the request into a LangGraph workflow. The workflow coordinates
research, writing, Facebook formatting, validation and evaluation. RAG
can provide relevant stored knowledge to the LLM, while safety checks
validate inputs and generated outputs. PostgreSQL and pgvector support
persistence and vector retrieval. LangSmith is used for workflow
tracing, and Docker Compose runs the Flask and PostgreSQL containers."

------------------------------------------------------------------------

# 2. LangGraph --- complete node and edge flow

``` mermaid
flowchart TD
    S([START]) --> A["input_guard"]
    A --> B["duplicate_check"]
    B --> C["researcher"]
    C --> D["research_guard"]
    D --> E{"Research validation"}
    E -->|"Pass"| F["writer"]
    E -->|"Fail"| X([Reject / stop handling])
    F --> G["article_guard"]
    G --> H{"Article validation"}
    H -->|"Pass"| I["facebook_writer"]
    H -->|"Fail"| X
    I --> J["draft_guard"]
    J --> K{"Draft validation"}
    K -->|"Pass"| L["evaluator"]
    K -->|"Fail"| X
    L --> M{"Quality decision"}
    M -->|"Revision needed"| N{"Revision attempts remain?"}
    N -->|"Yes"| O["Revise content"]
    O --> F
    N -->|"No"| P["confidence_evaluator"]
    M -->|"Evaluation complete"| P
    P --> T([END])

    classDef startend fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef node fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef decision fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:2px
    classDef reject fill:#fee2e2,stroke:#dc2626,color:#7f1d1d,stroke-width:2px
    class S,T startend
    class A,B,C,D,F,G,I,J,L,O,P node
    class E,H,K,M,N decision
    class X reject
```

## Nodes, normal edges and conditional edges

  -----------------------------------------------------------------------
  Concept                             In this workflow
  ----------------------------------- -----------------------------------
  Node                                A function or processing step, such
                                      as `researcher` or `writer`

  Normal edge                         Connects sequential steps

  Conditional edge                    Chooses a route based on validation
                                      or evaluation

  Cycle                               Routes from the revision step back
                                      to `writer`

  State                               Carries data between graph nodes

  Checkpoint                          Persists workflow state when
                                      configured
  -----------------------------------------------------------------------

### Important connections

-   `researcher → research_guard → writer`
-   `writer → article_guard → facebook_writer`
-   `facebook_writer → draft_guard → evaluator`
-   `evaluator → writer` when revision is required
-   `evaluator → confidence_evaluator` when evaluation is complete

**Interview explanation:** "I use normal edges for the sequential
stages, conditional edges for validation and quality decisions, and a
bounded revision cycle to send content back to the Writer Agent."

------------------------------------------------------------------------

# 3. RAG --- Retrieval-Augmented Generation

RAG means **Retrieval-Augmented Generation**. It allows an LLM to use
relevant information retrieved from a knowledge store rather than
relying only on information in its model weights.

``` mermaid
flowchart TD
    A(["User topic / research query"]) --> B["Prepare search query"]
    B --> C["Generate query embedding"]
    C --> D[("PostgreSQL + pgvector")]
    D --> E["Vector similarity search"]
    E --> F["Retrieve relevant stored content"]
    F --> G["Build context"]
    G --> H["Pass context to LLM / agent"]
    H --> I["Generate grounded response"]

    classDef input fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef process fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef store fill:#cffafe,stroke:#0891b2,color:#164e63,stroke-width:2px
    classDef output fill:#f3e8ff,stroke:#9333ea,color:#581c87,stroke-width:2px
    class A input
    class B,C,E,F,G,H process
    class D store
    class I output
```

### RAG stages

1.  **Query:** The agent receives a topic or question.
2.  **Embedding:** The query is represented as a vector using an
    embedding model.
3.  **Retrieval:** pgvector searches for similar stored vectors.
4.  **Context building:** Relevant retrieved content is assembled.
5.  **Generation:** The LLM uses the retrieved context to produce an
    answer or content.

### RAG and your database

The project database includes `facebook_post_embeddings`, which is the
table associated with Facebook post embeddings. PostgreSQL with pgvector
provides vector storage and similarity-search capability.

**Explanation:** "I use RAG to retrieve relevant stored
information using vector similarity search. The retrieved context can be
supplied to the LLM so generation is informed by the knowledge available
in the database."

> **Verify before the interview:** Confirm which exact agent nodes call
> the retrieval function, which embedding model is configured, and
> whether retrieval is used by the Researcher, Writer, or both. The
> chart shows the RAG concept and possible agent integration; it does
> not prove every agent invokes retrieval.

------------------------------------------------------------------------

# 4. Safety --- input and output guardrails

Safety controls help reduce harmful content and detect personally
identifiable information (PII).

``` mermaid
flowchart TD
    A(["User input / generated content"]) --> B["Relevant guard function"]
    B --> C["OpenAI Moderation"]
    C --> D["Guardrails AI"]
    D --> E["Microsoft Presidio"]
    E --> F["Custom Aadhaar / PAN recognizers"]
    F --> G{"Validation result"}
    G -->|"Pass"| H["Continue workflow"]
    G -->|"Fail"| I["Block / reject / flag"]
    H --> J["Next workflow stage"]

    classDef input fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef checks fill:#ffedd5,stroke:#ea580c,color:#7c2d12,stroke-width:2px
    classDef decision fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:2px
    classDef pass fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef fail fill:#fee2e2,stroke:#dc2626,color:#7f1d1d,stroke-width:2px
    class A input
    class B,C,D,E,F checks
    class G decision
    class H,J pass
    class I fail
```

### Safety components

  Component                   Purpose
  --------------------------- ---------------------------------------------------
  OpenAI Moderation           Screens content for potentially harmful material
  Guardrails AI               Applies configured output/input validation checks
  Microsoft Presidio          Detects and analyzes PII
  Custom Aadhaar recognizer   Detects Aadhaar-like patterns
  Custom PAN recognizer       Detects PAN-like patterns

### Where safety fits into the graph

``` mermaid
flowchart TD
    A["input_guard"] --> B["OpenAI Moderation / input checks"]
    B --> C["duplicate_check"]
    C --> D["researcher"]
    D --> E["research_guard"]
    E --> F["Research validation"]
    F --> G["writer"]
    G --> H["article_guard"]
    H --> I["Article / PII validation"]
    I --> J["facebook_writer"]
    J --> K["draft_guard"]
    K --> L["Draft / PII validation"]
    L --> M["evaluator"]

    classDef node fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef safety fill:#ffedd5,stroke:#ea580c,color:#7c2d12,stroke-width:2px
    class A,C,D,G,J,M node
    class B,E,F,H,I,K,L safety
```

**Explanation:** "I added safety checks at multiple stages.
Moderation screens potentially harmful content, and Presidio with custom
Indian identifier recognizers helps detect PII. Guardrails AI provides
configured validation checks."

> **Verify before the interview:** The exact guard function that calls
> each library, and whether a failed check blocks, retries or flags the
> content, must match your implementation.

------------------------------------------------------------------------

# 5. Database, memory and checkpoint persistence

``` mermaid
flowchart TD
    APP["LangGraph Application"]
    APP <--> DB[("PostgreSQL Database")]
    DB --> V["pgvector"]
    DB --> C["Conversation Memory"]
    DB --> P["Persistent Memory"]
    DB --> S["Session Memory"]
    DB --> CK["LangGraph Checkpoints"]
    DB --> AU["Audit Events"]
    V --> EM["facebook_post_embeddings"]

    classDef app fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef db fill:#cffafe,stroke:#0891b2,color:#164e63,stroke-width:2px
    classDef data fill:#f3e8ff,stroke:#9333ea,color:#581c87,stroke-width:2px
    class APP app
    class DB,V db
    class C,P,S,CK,AU,EM data
```

### Tables identified in the project database

-   `audit_events`
-   `checkpoint_blobs`
-   `checkpoint_migrations`
-   `checkpoint_writes`
-   `checkpoints`
-   `facebook_post_embeddings`
-   `memory_conversation`
-   `memory_persistent`
-   `memory_session`
-   `publish_idempotency`

**Explanation:** "PostgreSQL stores application data and workflow
persistence. pgvector supports vector search, and LangGraph checkpoint
tables support persisted graph state."

------------------------------------------------------------------------

# 6. LangSmith --- observability

``` mermaid
flowchart TD
    A["User request"] --> B["LangGraph execution"]
    B --> C["Researcher / Writer / Evaluator nodes"]
    C --> D["LLM calls"]
    B -.-> E["LangSmith"]
    D -.-> E
    E --> F["Execution traces"]
    E --> G["Inspect inputs and outputs"]
    E --> H["Debug workflow failures"]

    classDef app fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef observe fill:#fce7f3,stroke:#db2777,color:#831843,stroke-width:2px
    class A,B,C,D app
    class E,F,G,H observe
```

**Explanation:** "I used LangSmith to inspect LangGraph execution
traces and debug LLM and agent workflows."

------------------------------------------------------------------------

# 7. Docker Compose deployment

``` mermaid
flowchart TD
    U(["Browser"]) --> URL["http://localhost:5000"]
    URL --> APP["Flask App Container"]
    subgraph DC["Docker Compose"]
        APP
        DB["PostgreSQL Container"]
        VOL[("Persistent Docker Volume")]
        APP <--> DB
        DB --> VOL
    end

    classDef user fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef app fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    classDef data fill:#cffafe,stroke:#0891b2,color:#164e63,stroke-width:2px
    class U,URL user
    class APP app
    class DB,VOL data
```

### Commands used

Start:

``` powershell
docker compose up -d
```

Check containers:

``` powershell
docker compose ps
```

Follow app logs:

``` powershell
docker compose logs -f app
```

Stop containers:

``` powershell
docker compose stop
```

Start stopped containers:

``` powershell
docker compose start
```

Rebuild after code changes:

``` powershell
docker compose up -d --build
```

Dashboard: `http://localhost:5000`

Health endpoint: `http://localhost:5000/api/health`

------------------------------------------------------------------------

# 8. Human review and publishing control

``` mermaid
flowchart TD
    A["Confidence Evaluator / completed workflow"] --> B["Draft available for review"]
    B --> C["Human reviews draft"]
    C --> D{"Human decision"}
    D -->|"Approve"| E["Approved draft"]
    D -->|"Request changes"| F["Return for editing"]
    D -->|"Reject"| G["Rejected draft"]
    E --> H["Publishing integration"]
    H --> I["AUTO_PUBLISH_ENABLED=false"]
    I --> J["No automatic publishing"]

    classDef process fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:2px
    classDef decision fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:2px
    classDef safe fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
    class A,B,C,F process
    class D decision
    class E,G,H,I,J safe
```

**Important:** Treat human review as the application-level
review/publishing process unless the graph code explicitly implements it
as a LangGraph node. Automatic publishing is disabled with
`AUTO_PUBLISH_ENABLED=false`.

------------------------------------------------------------------------

# 9. Interview explanation --- section by section

### LangGraph

"I built a stateful workflow using LangGraph. Each node performs a
dedicated task, and edges control the sequence. Conditional edges handle
validation and evaluation decisions. A bounded revision loop sends
content back to the Writer Agent when improvement is needed."

### RAG

"I use Retrieval-Augmented Generation to retrieve relevant stored
knowledge using embeddings and vector similarity search in PostgreSQL
with pgvector. The retrieved context can be supplied to the LLM during
generation."

### Safety and guardrails

"I implemented multiple safety layers using OpenAI Moderation,
Guardrails AI and Microsoft Presidio. I also added custom recognizers
for Indian Aadhaar and PAN patterns to help detect sensitive
information."

### Persistence

"PostgreSQL stores application data, memory and workflow checkpoints.
pgvector supports embedding storage and similarity search."

### Observability

"I used LangSmith to trace and debug the LangGraph workflow and inspect
LLM execution."

### Deployment

"I containerized the Flask application and PostgreSQL database using
Docker Compose. They run as separate containers connected through the
Docker network, with persistent database storage."

------------------------------------------------------------------------

# 10. Final interview checklist --- verify these in source code

Before treating every diagram connection as an exact implementation detail, verify:

1.  `graph/workflow.py`: actual node registrations and edges.
2.  RAG retrieval function: which agent calls it and when.
3.  Embedding configuration: actual model used to create vectors.
4.  `facebook_post_embeddings`: actual schema and retrieval query.
5.  Safety functions: which guard invokes Moderation, Guardrails and
    Presidio.
6.  Revision logic: actual maximum attempts and routing.
7.  LangSmith: tracing configuration and successful trace availability.
8.  Docker Compose: actual services, environment variables and volume
    mapping.

**Do not claim a feature is implemented merely because it appears in an
architecture diagram. Explain only what you can demonstrate in the code
or running application.**
