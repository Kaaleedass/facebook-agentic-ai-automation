"""Bounded retry for transient failures and a process-local circuit breaker."""
import threading, time

class CircuitOpenError(RuntimeError): pass
class CircuitBreaker:
    def __init__(self, failures=5, reset_seconds=30):
        self.failures=failures; self.reset_seconds=reset_seconds; self.count=0; self.opened_at=None; self.lock=threading.Lock()
    def call(self, fn, *args, **kwargs):
        with self.lock:
            if self.opened_at and time.time()-self.opened_at < self.reset_seconds: raise CircuitOpenError('Service circuit is open; retry later')
            if self.opened_at and time.time()-self.opened_at >= self.reset_seconds: self.opened_at=None; self.count=0
        try:
            result=fn(*args,**kwargs)
            with self.lock: self.count=0; self.opened_at=None
            return result
        except Exception:
            with self.lock:
                self.count+=1
                if self.count>=self.failures: self.opened_at=time.time()
            raise

def _is_transient(exc):
    status=getattr(exc,'status_code',None) or getattr(getattr(exc,'response',None),'status_code',None)
    if status in (408,409,425,429) or (isinstance(status,int) and status>=500): return True
    return isinstance(exc,(TimeoutError,ConnectionError)) or any(x in type(exc).__name__.lower() for x in ('timeout','connection','temporar'))

def retry_transient(fn):
    """Retry only transient/idempotent operations, at most 3 attempts."""
    def wrapped(*args, **kwargs):
        delay=0.5
        for attempt in range(3):
            try: return fn(*args, **kwargs)
            except Exception as exc:
                if attempt==2 or not _is_transient(exc): raise
                time.sleep(delay); delay=min(delay*2,4)
    return wrapped
