
"""PostgreSQL persistence for memory, audit events and publishing idempotency."""

import json
from services.database import get_pool



def init_store():
    """Initialize application tables in PostgreSQL."""
    pool = get_pool()

    statements = [
        """
        CREATE TABLE IF NOT EXISTS memory_conversation (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id TEXT,
            run_id TEXT,
            content TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS memory_session (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id TEXT NOT NULL,
            session_key TEXT NOT NULL,
            summary TEXT,
            updated_at TIMESTAMPTZ DEFAULT NOW(),
            UNIQUE(user_id, session_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS memory_persistent (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id TEXT NOT NULL,
            memory_key TEXT NOT NULL,
            value TEXT,
            updated_at TIMESTAMPTZ DEFAULT NOW(),
            UNIQUE(user_id, memory_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS audit_events (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id TEXT,
            run_id TEXT,
            action TEXT NOT NULL,
            details JSONB NOT NULL,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS api_usage_events (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id TEXT, user_id TEXT, provider TEXT NOT NULL, model TEXT,
            operation TEXT NOT NULL, input_tokens BIGINT NOT NULL DEFAULT 0,
            output_tokens BIGINT NOT NULL DEFAULT 0, total_tokens BIGINT NOT NULL DEFAULT 0,
            billing_units NUMERIC(18,6) NOT NULL DEFAULT 0, billing_unit TEXT,
            cost_usd NUMERIC(18,10) NOT NULL DEFAULT 0, cost_inr NUMERIC(18,6) NOT NULL DEFAULT 0,
            latency_seconds NUMERIC(18,6), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS publish_idempotency (
            key TEXT PRIMARY KEY,
            user_id TEXT,
            run_id TEXT,
            post_id TEXT,
            status TEXT NOT NULL,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """
    ]

    with pool.connection() as conn:
        for statement in statements:
            conn.execute(statement)


def audit(user_id, run_id, action, **details):
    init_store()

    with get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO audit_events
                (user_id, run_id, action, details)
            VALUES (%s, %s, %s, %s::jsonb)
            """,
            (user_id, run_id, action,
             json.dumps(details, default=str))
        )


def add_conversation(user_id, run_id, content):
    init_store()

    with get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO memory_conversation
                (user_id, run_id, content)
            VALUES (%s, %s, %s)
            """,
            (user_id, run_id, content[:8000])
        )


def save_session_summary(user_id, session_key, summary):
    init_store()

    with get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO memory_session
                (user_id, session_key, summary, updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (user_id, session_key)
            DO UPDATE SET
                summary = EXCLUDED.summary,
                updated_at = NOW()
            """,
            (user_id, session_key, summary[:8000])
        )


def get_session_summary(user_id, session_key):
    init_store()

    with get_pool().connection() as conn:
        result = conn.execute(
            """
            SELECT summary
            FROM memory_session
            WHERE user_id = %s AND session_key = %s
            """,
            (user_id, session_key)
        ).fetchone()

        return result["summary"] if result else ""


def set_persistent_memory(user_id, key, value):
    init_store()

    with get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO memory_persistent
                (user_id, memory_key, value, updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (user_id, memory_key)
            DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = NOW()
            """,
            (user_id, key, value[:4000])
        )


def get_persistent_memories(user_id):
    init_store()

    with get_pool().connection() as conn:
        rows = conn.execute(
            """
            SELECT memory_key, value
            FROM memory_persistent
            WHERE user_id = %s
            """,
            (user_id,)
        ).fetchall()

        return rows


def reserve_publish(key, user_id, run_id):
    """Atomically reserve a publishing idempotency key."""
    init_store()

    with get_pool().connection() as conn:
        result = conn.execute(
            """
            INSERT INTO publish_idempotency
                (key, user_id, run_id, status)
            VALUES (%s, %s, %s, 'reserved')
            ON CONFLICT (key) DO NOTHING
            RETURNING key
            """,
            (key, user_id, run_id)
        ).fetchone()

        return result is not None


def finish_publish(key, post_id, status="published"):
    init_store()

    with get_pool().connection() as conn:
        conn.execute(
            """
            UPDATE publish_idempotency
            SET post_id = %s, status = %s
            WHERE key = %s
            """,
            (post_id, status, key)
        )


def get_audit_events(limit=100):
    init_store()

    limit = max(1, min(int(limit), 500))

    with get_pool().connection() as conn:
        return conn.execute(
            """
            SELECT *
            FROM audit_events
            ORDER BY id DESC
            LIMIT %s
            """,
            (limit,)
        ).fetchall()


def record_api_usage(run_id, user_id, provider, operation, model=None, input_tokens=0, output_tokens=0, billing_units=0, billing_unit=None, cost_usd=0.0, latency_seconds=None):
    """Append one provider usage event; never overwrite historical monthly spend."""
    from decimal import Decimal
    import os
    init_store()
    fx = Decimal(os.getenv("USD_TO_INR", "86.0"))
    usd = Decimal(str(cost_usd or 0))
    inr = usd * fx
    with get_pool().connection() as conn:
        conn.execute(
            """INSERT INTO api_usage_events
            (run_id,user_id,provider,model,operation,input_tokens,output_tokens,total_tokens,billing_units,billing_unit,cost_usd,cost_inr,latency_seconds)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id,user_id,provider,model,operation,int(input_tokens or 0),int(output_tokens or 0),
             int(input_tokens or 0)+int(output_tokens or 0),billing_units,billing_unit,usd,inr,latency_seconds))

def get_monthly_usage(user_id=None):
    init_store()
    sql = """SELECT date_trunc('month',created_at) AS month,
        SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,
        SUM(total_tokens) AS total_tokens,SUM(cost_usd) AS cost_usd,SUM(cost_inr) AS cost_inr,
        SUM(CASE WHEN operation='whisper_transcription' THEN billing_units ELSE 0 END) AS audio_minutes,
        SUM(CASE WHEN operation='image_generation' THEN billing_units ELSE 0 END) AS images,
        COUNT(*) AS api_calls FROM api_usage_events"""
    params=()
    if user_id is not None:
        sql += " WHERE user_id=%s"; params=(user_id,)
    sql += " GROUP BY 1 ORDER BY 1 DESC LIMIT 24"
    with get_pool().connection() as conn:
        rows=conn.execute(sql,params).fetchall()
    return [{k:(v.isoformat() if hasattr(v,'isoformat') else float(v) if hasattr(v,'as_tuple') else v) for k,v in row.items()} for row in rows]
