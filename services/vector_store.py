"""PostgreSQL/pgvector storage: topic vectors for deduplication, post vectors for RAG."""
import os, re, time
import psycopg
from openai import OpenAI
from pgvector import Vector
from pgvector.psycopg import register_vector
from config import EMBEDDING_MODEL, EMBEDDING_DIMENSIONS, DUPLICATE_THRESHOLD
from monitoring.logger import log_event
from monitoring.metrics import record_embedding_usage
from services.reranker import rerank


def connect_db():
    url = os.getenv("DATABASE_URL")
    if url:
        conn = psycopg.connect(url)
    else:
        required = ["PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD"]
        missing = [k for k in required if not os.getenv(k)]
        if missing:
            raise RuntimeError("Database configuration missing: " + ", ".join(missing))
        conn = psycopg.connect(host=os.getenv("PGHOST"), port=os.getenv("PGPORT", "5432"),
            dbname=os.getenv("PGDATABASE"), user=os.getenv("PGUSER"), password=os.getenv("PGPASSWORD"))
    register_vector(conn)
    return conn


def ensure_schema():
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute(f"""CREATE TABLE IF NOT EXISTS facebook_post_embeddings (
            facebook_post_id TEXT PRIMARY KEY, page_id TEXT NOT NULL, post_text TEXT NOT NULL,
            created_time TIMESTAMPTZ, permalink_url TEXT,
            embedding vector({EMBEDDING_DIMENSIONS}) NOT NULL, embedding_model TEXT NOT NULL,
            topic_text TEXT, topic_embedding vector({EMBEDDING_DIMENSIONS}),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
        cur.execute("ALTER TABLE facebook_post_embeddings ADD COLUMN IF NOT EXISTS topic_text TEXT")
        cur.execute(f"ALTER TABLE facebook_post_embeddings ADD COLUMN IF NOT EXISTS topic_embedding vector({EMBEDDING_DIMENSIONS})")
        cur.execute("CREATE INDEX IF NOT EXISTS facebook_post_embeddings_hnsw_idx ON facebook_post_embeddings USING hnsw (embedding vector_cosine_ops)")
        cur.execute("CREATE INDEX IF NOT EXISTS facebook_topic_embeddings_hnsw_idx ON facebook_post_embeddings USING hnsw (topic_embedding vector_cosine_ops) WHERE topic_embedding IS NOT NULL")


def embed(text, run_id=None):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Embedding input must be non-empty")
    started = time.perf_counter()
    result = OpenAI().embeddings.create(model=EMBEDDING_MODEL, input=[text.strip()], dimensions=EMBEDDING_DIMENSIONS)
    latency = (time.perf_counter() - started) * 1000
    if run_id:
        record_embedding_usage(run_id, getattr(result, "usage", None), latency)
    log_event("embedding_call", run_id=run_id, latency_ms=round(latency, 2),
        tokens=int(getattr(getattr(result, "usage", None), "prompt_tokens", 0) or 0))
    values = result.data[0].embedding
    if len(values) != EMBEDDING_DIMENSIONS:
        raise ValueError(f"Embedding dimension mismatch: expected {EMBEDDING_DIMENSIONS}, got {len(values)}")
    return values


def _norm(s):
    return " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))


def _legacy_topic(post_text):
    text = (post_text or "").strip()
    if not text:
        return ""
    first = re.split(r"(?<=[.!?])\s+|\n", text, maxsplit=1)[0]
    return re.sub(r"^[#*\s]+", "", first).strip()[:500] or text[:500]


def backfill_topic_embeddings(batch_size=500, run_id=None):
    """One-time legacy migration; inferred topics use each post's opening sentence."""
    ensure_schema()
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT facebook_post_id, post_text FROM facebook_post_embeddings WHERE topic_embedding IS NULL ORDER BY updated_at DESC LIMIT %s", (int(batch_size),))
        rows = cur.fetchall()
        updated = 0
        for post_id, post_text in rows:
            topic = _legacy_topic(post_text)
            if not topic:
                continue
            vec = Vector(embed(topic, run_id))
            cur.execute("UPDATE facebook_post_embeddings SET topic_text=%s, topic_embedding=%s WHERE facebook_post_id=%s AND topic_embedding IS NULL", (topic, vec, post_id))
            updated += cur.rowcount
    log_event("topic_embedding_backfill", updated=updated)
    return {"updated": updated, "examined": len(rows)}


def search_similar_posts(query, limit=5, run_id=None):
    """Search full post embeddings; this is the RAG retrieval index."""
    vec = Vector(embed(query, run_id))
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("""SELECT facebook_post_id, post_text, permalink_url, 1-(embedding <=> %s) AS similarity
            FROM facebook_post_embeddings ORDER BY embedding <=> %s LIMIT %s""", (vec, vec, int(limit)))
        rows = cur.fetchall()
    candidates = [{"facebook_post_id": r[0], "post_text": r[1], "permalink_url": r[2], "similarity": float(r[3])} for r in rows]
    return rerank(query, candidates, limit)


def retrieve_relevant_posts(query, limit=4, min_similarity=None, run_id=None):
    """Retrieve relevant published posts for researcher context, not duplicate decisions."""
    if min_similarity is None:
        min_similarity = float(os.getenv("RAG_MIN_SIMILARITY", "0.25"))
    candidates = search_similar_posts(query, limit=max(int(limit), 8), run_id=run_id)
    return [x for x in candidates if float(x.get("similarity", 0)) >= min_similarity][:int(limit)]


def check_duplicate_post(text, threshold=None, run_id=None):
    """Compare incoming topic embedding only with stored topic embeddings."""
    threshold = float(DUPLICATE_THRESHOLD if threshold is None else threshold)
    topic = (text or "").strip()
    if not topic:
        raise ValueError("Duplicate-check topic cannot be empty")
    vec = Vector(embed(topic, run_id))
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("""SELECT facebook_post_id, post_text, permalink_url, topic_text,
            1-(topic_embedding <=> %s) AS similarity
            FROM facebook_post_embeddings WHERE topic_embedding IS NOT NULL
            ORDER BY topic_embedding <=> %s LIMIT 20""", (vec, vec))
        rows = cur.fetchall()
    candidates = []
    for r in rows:
        sim = float(r[4] or 0)
        candidates.append({"facebook_post_id": r[0], "post_text": r[1], "permalink_url": r[2],
            "topic_text": r[3] or "", "similarity": sim, "topic_similarity": sim,
            "exact_topic_match": bool(_norm(topic) and _norm(topic) == _norm(r[3]))})
    ranked = rerank(topic, candidates, 5)
    duplicates = [x for x in ranked if x["exact_topic_match"] or x["topic_similarity"] >= threshold]
    return {"is_duplicate": bool(duplicates), "threshold": threshold, "matches": duplicates[:3], "top_matches": ranked}


def save_published_post(post_id, text, topic=None, page_id=None, created_time=None, permalink_url=None, run_id=None):
    """Persist both complete post vector (RAG) and original topic vector (dedup)."""
    if not post_id:
        raise ValueError("Facebook post ID is required")
    post_vec = Vector(embed(text, run_id))
    topic_text = (topic or "").strip()
    topic_vec = Vector(embed(topic_text, run_id)) if topic_text else None
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO facebook_post_embeddings
            (facebook_post_id,page_id,post_text,created_time,permalink_url,embedding,embedding_model,topic_text,topic_embedding,updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
            ON CONFLICT (facebook_post_id) DO UPDATE SET
            page_id=EXCLUDED.page_id, post_text=EXCLUDED.post_text,
            created_time=COALESCE(EXCLUDED.created_time,facebook_post_embeddings.created_time),
            permalink_url=COALESCE(EXCLUDED.permalink_url,facebook_post_embeddings.permalink_url),
            embedding=EXCLUDED.embedding, embedding_model=EXCLUDED.embedding_model,
            topic_text=COALESCE(EXCLUDED.topic_text,facebook_post_embeddings.topic_text),
            topic_embedding=COALESCE(EXCLUDED.topic_embedding,facebook_post_embeddings.topic_embedding), updated_at=NOW()""",
            (post_id, page_id or os.getenv("FACEBOOK_PAGE_ID", ""), text, created_time, permalink_url,
             post_vec, EMBEDDING_MODEL, topic_text or None, topic_vec))
    log_event("vector_post_saved", facebook_post_id=post_id)
    return {"saved": True, "facebook_post_id": post_id, "topic_saved": bool(topic_text)}


def update_post_topic(post_id, topic, run_id=None):
    """Attach a known original topic to an already-published legacy post."""
    topic = (topic or "").strip()
    if not post_id or not topic:
        raise ValueError("Both post_id and topic are required")
    topic_vec = Vector(embed(topic, run_id))
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE facebook_post_embeddings SET topic_text=%s, topic_embedding=%s, updated_at=NOW() WHERE facebook_post_id=%s",
            (topic, topic_vec, post_id),
        )
        if cur.rowcount == 0:
            raise LookupError(f"Published post not found: {post_id}")
    return {"updated": True, "facebook_post_id": post_id, "topic_text": topic}


def get_post_history(limit=10):
    with connect_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT facebook_post_id,post_text,permalink_url,updated_at FROM facebook_post_embeddings ORDER BY updated_at DESC LIMIT %s", (int(limit),))
        return [{"facebook_post_id": r[0], "post_text": r[1], "permalink_url": r[2], "updated_at": r[3].isoformat()} for r in cur.fetchall()]
