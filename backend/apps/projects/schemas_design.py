from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID

from ninja import Field, Schema

from .models_applications import Application

TemplateStatusLiteral = Literal["DRAFT", "APPROVED"]


class DesignGuideIn(Schema):
    name: str = Field(..., min_length=1, max_length=150)
    description: str = ""
    penpot_ref: str = Field(default="", max_length=500)
    tokens_version: str = Field(default="", max_length=64)
    tokens_json: dict[str, Any] = Field(default_factory=dict)
    tokens_filename: str = Field(default="", max_length=255)


class DesignGuideUpdateIn(Schema):
    name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    description: Optional[str] = None
    penpot_ref: Optional[str] = Field(default=None, max_length=500)
    tokens_version: Optional[str] = Field(default=None, max_length=64)
    tokens_json: Optional[dict[str, Any]] = None
    tokens_filename: Optional[str] = Field(default=None, max_length=255)


class DesignGuideOut(Schema):
    id: UUID
    name: str
    description: str = ""
    penpot_ref: str = ""
    tokens_version: str = ""
    tokens_json: dict[str, Any] = Field(default_factory=dict)
    tokens_filename: str = ""
    tokens_updated_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ImplementationTemplateIn(Schema):
    name: str = Field(..., min_length=1, max_length=150)
    description: str = ""
    design_guide_id: Optional[UUID] = None
    dummy_profile: Application.DummyProfile = Application.DummyProfile.WEB_MOCK
    technology: str = Field(default="", max_length=120)
    git_url: str = Field(default="", max_length=500)
    repo_path: str = Field(default="", max_length=500)
    template_path: str = Field(default="", max_length=500)
    skill_id: str = Field(default="none", max_length=64)
    component_library: str = Field(default="", max_length=150)
    pinned_commit: str = Field(default="", max_length=64)
    status: TemplateStatusLiteral = "DRAFT"


class ImplementationTemplateUpdateIn(Schema):
    name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    description: Optional[str] = None
    design_guide_id: Optional[UUID] = None
    dummy_profile: Optional[Application.DummyProfile] = None
    technology: Optional[str] = Field(default=None, max_length=120)
    git_url: Optional[str] = Field(default=None, max_length=500)
    repo_path: Optional[str] = Field(default=None, max_length=500)
    template_path: Optional[str] = Field(default=None, max_length=500)
    skill_id: Optional[str] = Field(default=None, max_length=64)
    component_library: Optional[str] = Field(default=None, max_length=150)
    pinned_commit: Optional[str] = Field(default=None, max_length=64)
    status: Optional[TemplateStatusLiteral] = None


class ImplementationTemplateOut(Schema):
    id: UUID
    name: str
    description: str = ""
    design_guide_id: Optional[UUID] = None
    design_guide_name: str = ""
    dummy_profile: Application.DummyProfile = Application.DummyProfile.WEB_MOCK
    technology: str = ""
    git_url: str = ""
    repo_path: str = ""
    template_path: str = ""
    skill_id: str = "none"
    component_library: str = ""
    pinned_commit: str = ""
    status: TemplateStatusLiteral = "DRAFT"
    created_at: datetime
    updated_at: datetime


class ImplementationTemplateSuggestionOut(Schema):
    template: ImplementationTemplateOut
    score: int
    match_reasons: list[str] = Field(default_factory=list)
    is_recommended: bool = False


class DesignBundleImportIn(Schema):
    content: str = ""
    git_url: str = Field(default="", max_length=500)
    file_path: str = Field(default="", max_length=500)
    ref: str = Field(default="", max_length=120)
    filename: str = Field(default="", max_length=255)
    dry_run: bool = False


class DesignBundleImportOut(Schema):
    guides_created: int
    guides_updated: int
    templates_created: int
    templates_updated: int
    guide_names: list[str] = Field(default_factory=list)
    template_names: list[str] = Field(default_factory=list)
    dry_run: bool = False
    source_type: str = "FILE"
    source_ref: str = ""
