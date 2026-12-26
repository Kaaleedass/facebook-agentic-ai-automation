from services.chunking import chunk_text
from services.reranker import rerank
from services.tool_registry import authorize_tool
from services.resilience import CircuitBreaker, CircuitOpenError
from services.schemas import ResearchResult, ArticleResult
import pytest

def test_chunk_text_preserves_short_facebook_post():
    assert chunk_text('short post') == ['short post']

def test_chunk_text_splits_long_text():
    chunks=chunk_text('word '*1000,max_chars=200,overlap=20)
    assert len(chunks)>1 and all(chunks)

def test_reranker_combines_vector_and_lexical_similarity():
    result=rerank('retail customer churn',[{'post_text':'reducing retail churn','similarity':0.8},{'post_text':'weather forecast','similarity':0.81}])
    assert result[0]['post_text']=='reducing retail churn'

def test_tool_registry_role_permissions():
    authorize_tool('get_post_history','viewer')
    with pytest.raises(PermissionError): authorize_tool('get_audit_events','viewer')
    with pytest.raises(PermissionError): authorize_tool('not_registered','admin')

def test_circuit_breaker_opens_after_failures():
    breaker=CircuitBreaker(failures=2,reset_seconds=60)
    def fail(): raise RuntimeError('down')
    with pytest.raises(RuntimeError): breaker.call(fail)
    with pytest.raises(RuntimeError): breaker.call(fail)
    with pytest.raises(CircuitOpenError): breaker.call(lambda: 'ok')

def test_structured_schemas_validate():
    ResearchResult(key_insights=['a','b','c'])
    ArticleResult(title='T',summary='S',sections=['one','two'],conclusion='end')


def test_duplicate_detection_is_only_in_initial_topic_node():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    graph = (root / 'graph' / 'workflow.py').read_text(encoding='utf-8')
    app = (root / 'app.py').read_text(encoding='utf-8')
    assert graph.count('check_duplicate_post(') == 1
    assert 'check_duplicate_post(' not in app
    draft_guard_source = graph.split('def draft_guard', 1)[1].split('def evaluator_node', 1)[0]
    assert 'check_duplicate_post' not in draft_guard_source
