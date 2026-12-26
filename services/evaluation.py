"""Bounded quality checks. Not a substitute for source-backed fact checking."""
from services.llm import invoke_tracked
from services.schemas import QualityResult
import json

def evaluate_draft(run_id, draft, source_text, threshold=0.72):
    prompt=f'''Evaluate the Facebook draft against its supplied source material. Return JSON only with score (0..1), passed (boolean), issues (array), revision_instructions (string). Penalize unsupported factual claims, missing clarity, excessive length, and missing call to action. Do not claim external facts are verified. Pass only if score >= {threshold}.\nSOURCE:\n{source_text[:10000]}\nDRAFT:\n{draft[:5000]}'''
    raw=invoke_tracked(run_id,'evaluator',prompt)
    try:
        data=json.loads(raw[raw.find('{'):raw.rfind('}')+1])
        result=QualityResult.model_validate(data)
    except Exception:
        result=QualityResult(score=0.0,passed=False,issues=['Evaluator returned invalid structured JSON'],revision_instructions='Return a concise, source-grounded draft in the required format.')
    return result.model_dump()
