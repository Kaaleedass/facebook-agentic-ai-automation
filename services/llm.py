import os, time
from langchain_openai import ChatOpenAI
from monitoring.metrics import usage_from_response
from monitoring.logger import log_event
from app_state import RUNS, RUNS_LOCK
from services.resilience import CircuitBreaker, retry_transient

_breaker=CircuitBreaker(failures=5,reset_seconds=30)
def get_llm():
    if not os.getenv('OPENAI_API_KEY'): raise RuntimeError('OPENAI_API_KEY is missing from .env')
    return ChatOpenAI(model=os.getenv('OPENAI_MODEL','gpt-4o-mini'),temperature=0,api_key=os.getenv('OPENAI_API_KEY'),timeout=45,max_retries=0)

@retry_transient
def _invoke(prompt):
    return _breaker.call(get_llm().invoke,prompt)

def invoke_tracked(run_id, agent, prompt):
    started=time.perf_counter()
    response=_invoke(prompt)
    latency=(time.perf_counter()-started)*1000
    usage=usage_from_response(response)
    with RUNS_LOCK:
        run=RUNS.get(run_id)
        if run:
            from monitoring.metrics import add_metrics
            add_metrics(run,agent,usage,latency)
    log_event('llm_call',run_id=run_id,agent=agent,latency_ms=round(latency,2),**usage)
    return str(response.content).strip()
