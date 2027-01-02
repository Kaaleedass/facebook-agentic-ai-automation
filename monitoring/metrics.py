import os
from config import INPUT_USD_PER_1M, OUTPUT_USD_PER_1M

def usage_from_response(response):
    usage = getattr(response, 'usage_metadata', None) or {}
    inp = int(usage.get('input_tokens', 0) or 0)
    out = int(usage.get('output_tokens', 0) or 0)
    return {'input_tokens': inp, 'output_tokens': out, 'total_tokens': inp + out,
            'cost_usd': inp * INPUT_USD_PER_1M / 1_000_000 + out * OUTPUT_USD_PER_1M / 1_000_000}

def _persist(run, provider, operation, usage, latency_ms, model=None, billing_units=0, billing_unit=None):
    try:
        from services.persistence import record_api_usage
        record_api_usage(run.get('id'), run.get('user_id'), provider, operation, model,
            usage.get('input_tokens', 0), usage.get('output_tokens', 0), billing_units,
            billing_unit, usage.get('cost_usd', 0), (latency_ms or 0) / 1000)
    except Exception:
        # Do not break the workflow if telemetry persistence is unavailable.
        from monitoring.logger import log_event
        log_event('usage_persistence_failed', run_id=run.get('id'), operation=operation)

def add_metrics(run, agent, usage, latency_ms):
    run.setdefault('metrics', {'input_tokens':0,'output_tokens':0,'total_tokens':0,'cost_usd':0.0,'api_calls':0,'api_latency_ms':0.0,'agents':[]})
    m=run['metrics']
    for k in ('input_tokens','output_tokens','total_tokens','cost_usd'):
        m[k] += usage.get(k,0)
    m['api_calls'] += 1; m['api_latency_ms'] += latency_ms
    m['agents'].append({'agent':agent, **usage, 'latency_ms':round(latency_ms,2)})
    _persist(run, 'openai', 'chat_completion', usage, latency_ms, os.getenv('OPENAI_MODEL','gpt-4o-mini'))

def record_embedding_usage(run_id, usage_obj, latency_ms):
    import os
    from app_state import RUNS, RUNS_LOCK
    tokens=int(getattr(usage_obj,'prompt_tokens',0) or 0)
    rate=float(os.getenv('EMBEDDING_USD_PER_1M','0.02'))
    cost=tokens*rate/1_000_000
    with RUNS_LOCK:
        run=RUNS.get(run_id)
        if run:
            m=run.setdefault('metrics',{})
            m['embedding_tokens']=m.get('embedding_tokens',0)+tokens
            m['embedding_cost_usd']=m.get('embedding_cost_usd',0.0)+cost
            m['embedding_latency_ms']=m.get('embedding_latency_ms',0.0)+latency_ms
            m['input_tokens']=m.get('input_tokens',0)+tokens
            m['total_tokens']=m.get('total_tokens',0)+tokens
            m['cost_usd']=m.get('cost_usd',0.0)+cost
            m['api_calls']=m.get('api_calls',0)+1
            m['api_latency_ms']=m.get('api_latency_ms',0.0)+latency_ms
            _persist(run,'openai','embedding',{'input_tokens':tokens,'output_tokens':0,'cost_usd':cost},latency_ms,os.getenv('OPENAI_EMBEDDING_MODEL','text-embedding-3-small'))
