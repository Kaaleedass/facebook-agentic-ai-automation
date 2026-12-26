
from pydantic import BaseModel, Field, field_validator


class ResearchResult(BaseModel):
    key_insights: list[str] = Field(min_length=3, max_length=7)
    claims_needing_verification: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class ArticleSection(BaseModel):
    heading: str
    content: str


class ArticleResult(BaseModel):
    title: str
    summary: str
    sections: list[ArticleSection] = Field(min_length=2, max_length=5)
    conclusion: str

    @field_validator("sections", mode="before")
    @classmethod
    def normalize_sections(cls, value):
        """Support both legacy string sections and structured sections."""

        if not isinstance(value, list):
            return value

        normalized = []

        for index, section in enumerate(value):
            if isinstance(section, str):
                normalized.append({
                    "heading": f"Section {index + 1}",
                    "content": section,
                })
            else:
                normalized.append(section)

        return normalized


class QualityResult(BaseModel):
    score: float = Field(ge=0, le=1)
    passed: bool
    issues: list[str] = Field(default_factory=list)
    revision_instructions: str = ""


class ConfidenceResult(BaseModel):
    relevance: float = Field(ge=0, le=100)
    factual_consistency: float = Field(ge=0, le=100)
    content_quality: float = Field(ge=0, le=100)
    facebook_suitability: float = Field(ge=0, le=100)
    safety: float = Field(ge=0, le=100)
    rationale: str = ""
    factual_concerns: list[str] = Field(default_factory=list)
