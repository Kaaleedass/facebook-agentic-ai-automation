import pytest
from services.resilience import CircuitBreaker, CircuitOpenError, _is_transient

def test_circuit_breaker_returns_successful_result():
    breaker = CircuitBreaker(failures=2, reset_seconds=60)
    assert breaker.call(lambda x: x * 2, 4) == 8

def test_circuit_breaker_opens_after_configured_failures():
    breaker = CircuitBreaker(failures=2, reset_seconds=60)
    def fail():
        raise RuntimeError("service down")
    with pytest.raises(RuntimeError): breaker.call(fail)
    with pytest.raises(RuntimeError): breaker.call(fail)
    with pytest.raises(CircuitOpenError): breaker.call(lambda: "success")

def test_transient_connection_error_is_retryable():
    assert _is_transient(ConnectionError("network unavailable"))

def test_non_transient_value_error_is_not_retryable():
    assert not _is_transient(ValueError("bad input"))
