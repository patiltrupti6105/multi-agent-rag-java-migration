"""Structured outputs used only by the A3 multi-agent approach."""

from pydantic import BaseModel, ConfigDict, Field

from src.schemas import EditSet


class A3AgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class A3Analysis(A3AgentOutput):
    summary: str = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    relevant_files: list[str] = Field(default_factory=list)
    dependency_issues: list[str] = Field(default_factory=list)
    configuration_issues: list[str] = Field(default_factory=list)


class A3PlanStep(A3AgentOutput):
    title: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    files: list[str] = Field(default_factory=list)
    change_description: str = Field(min_length=1)
    depends_on: list[int] = Field(default_factory=list)


class A3MigrationPlan(A3AgentOutput):
    summary: str = Field(min_length=1)
    steps: list[A3PlanStep] = Field(default_factory=list)
    validation_focus: list[str] = Field(default_factory=list)


class A3Diagnosis(A3AgentOutput):
    summary: str = Field(min_length=1)
    error_signatures: list[str] = Field(default_factory=list)
    likely_causes: list[str] = Field(default_factory=list)
    affected_files: list[str] = Field(default_factory=list)
    repair_recommendations: list[str] = Field(default_factory=list)


class A3EditSet(EditSet):
    """Migration edit response for A3 with optional model-reported references."""

    used_knowledge_ids: list[str] = Field(default_factory=list)
