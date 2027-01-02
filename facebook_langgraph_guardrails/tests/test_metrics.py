from monitoring.metrics import usage_from_response
class Fake:
    usage_metadata={'input_tokens':120,'output_tokens':30}
def test_usage_metadata():
    m=usage_from_response(Fake())
    assert m['input_tokens']==120
    assert m['output_tokens']==30
    assert m['total_tokens']==150
    assert m['cost_usd']>0
