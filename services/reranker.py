


"""Lightweight lexical reranker after pgvector candidate retrieval.
It is deterministic and local; cosine similarity remains the primary signal."""
import re

def _terms(s): return {x for x in re.findall(r'[a-z0-9]{3,}',(s or '').lower())}
def rerank(query, candidates, limit=5):
    q=_terms(query); out=[]
    for item in candidates:
        t=_terms(item.get('post_text',''))
        overlap=len(q&t)/max(1,len(q|t))
        score=0.85*float(item.get('similarity',0))+0.15*overlap
        out.append({**item,'lexical_overlap':round(overlap,4),'rerank_score':round(score,4)})
    return sorted(out,key=lambda x:x['rerank_score'],reverse=True)[:limit]
