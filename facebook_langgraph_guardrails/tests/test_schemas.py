import pytest
from pydantic import ValidationError
from services.schemas import ResearchResult, ArticleResult, QualityResult, ConfidenceResult

def test_research_result_requires_three_to_seven_insights():
    ResearchResult(key_insights=["a", "b", "c"])
    with pytest.raises(ValidationError):
        ResearchResult(key_insights=["only two", "insights"])

def test_article_result_normalizes_legacy_string_sections():
    result = ArticleResult(title="Title", summary="Summary", sections=["First", "Second"], conclusion="End")
    assert result.sections[0].heading == "Section 1"
    assert result.sections[0].content == "First"

def test_article_result_accepts_structured_sections():
    result = ArticleResult(title="Title", summary="Summary", sections=[{"heading": "Intro", "content": "Body"}, {"heading": "Next", "content": "More"}], conclusion="End")
    assert result.sections[0].heading == "Intro"

def test_quality_score_must_be_between_zero_and_one():
    QualityResult(score=0.8, passed=True)
    with pytest.raises(ValidationError):
        QualityResult(score=1.2, passed=True)

def test_confidence_dimensions_must_be_between_zero_and_100():
    ConfidenceResult(relevance=80, factual_consistency=90, content_quality=75, facebook_suitability=85, safety=100)
    with pytest.raises(ValidationError):
        ConfidenceResult(relevance=101, factual_consistency=90, content_quality=75, facebook_suitability=85, safety=100)
