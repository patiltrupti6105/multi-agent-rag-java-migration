"""Shared, provider-independent data models used across the project."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class FileChange(BaseModel):
    """Describe the complete replacement content for one project file."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(min_length=1, description="Path of the file to change")
    new_content: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(
        description="Complete new content of the file"
    )
    reason: str = Field(min_length=1, description="Why the file should change")


class EditSet(BaseModel):
    """A complete proposed set of file changes and a short summary."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    changes: list[FileChange]
    summary: str = Field(min_length=1, description="Short summary of the changes")


class A2EditSet(EditSet):
    """A2 response schema with model-reported retrieval references."""

    # Optional so a valid A2 edit proposal remains usable when the model omits it.
    used_knowledge_ids: list[str] = Field(default_factory=list)
