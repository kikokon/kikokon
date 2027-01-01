from uuid import UUID
from datetime import datetime
from typing import Any, Optional, List
from ninja import Field, Schema
from apps.tasks.schemas import TaskKindIn


# --- DSGVO / Verarbeitungsverzeichnis ---

class DataProcessingRecordIn(Schema):
    project_id: Optional[UUID] = None
    activity_name: str
    description: str = ""
    data_categories: List[str] = []
    affected_groups: str = "Mitarbeiter, Systemnutzer"
    data_origin: str = "Direkterhebung beim Nutzer"
    recipients: List[str] = []
    processing_systems: List[str] = []
    retention_period: str = "Bis zum Wegfall des Verarbeitungszwecks"
    legal_basis: str = "LEGITIMATE_INTEREST"
    is_third_country_transfer: bool = False
    technical_measures: str = "TLS, Rollen-Rechte, Logging"


class DataProcessingRecordOut(Schema):
    id: UUID
    project_id: Optional[UUID] = None
    project_name: Optional[str] = None
    activity_name: str
    description: str
    data_categories: List[str]
    affected_groups: str
    data_origin: str
    recipients: List[str]
    processing_systems: List[str]
    retention_period: str
    legal_basis: str
    is_third_country_transfer: bool
    technical_measures: str
    created_at: datetime
    updated_at: datetime


# --- CVE Security Alerts & Dependabot Webhook ---

class SecurityAlertIn(TaskKindIn):
    project_id: Optional[UUID] = None
    cve_id: str = ""
    package_name: str
    vulnerable_version: str = ""
    patched_version: str = ""
    severity: str = "HIGH"
    summary: str
    auto_create_task: bool = True
    # TW-504: CI-Audit meldet alle Stufen; per Ausnahme unterdrückte Funde kommen als DISMISSED.
    status: str = "OPEN"  # OPEN | DISMISSED
    dismiss_reason: str = ""
    source: str = "MANUAL"  # MANUAL | CI_AUDIT


class SecurityAlertKeyIn(Schema):
    cve_id: str = ""
    package_name: str
    vulnerable_version: str = ""


class SecurityAlertResolveIn(Schema):
    project_id: Optional[UUID] = None
    source: str = "CI_AUDIT"
    active: List[SecurityAlertKeyIn] = []


class SecurityAlertResolveOut(Schema):
    resolved: int
    resolved_ids: List[UUID]


class SecurityAlertOut(Schema):
    id: UUID
    project_id: Optional[UUID] = None
    project_name: Optional[str] = None
    cve_id: str
    package_name: str
    vulnerable_version: str
    patched_version: str
    severity: str
    status: str
    source: str = "MANUAL"
    summary: str
    created_task_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class SecurityAlertUpdateIn(Schema):
    status: str  # OPEN | IN_PROGRESS | RESOLVED | DISMISSED
    ignore_reason: Optional[str] = None


# --- Abnahmeprotokoll (Sign-Off) Schema ---

class AcceptanceProtocolOut(Schema):
    protocol_id: str
    project_name: str
    thread_title: str
    tested_by: str
    test_date: datetime
    test_scope: str
    test_cases_count: int
    test_cases_passed: int
    status: str
    markdown_content: str


# --- Prüfkataloge (TW-429) ---

class CheckCatalogImportIn(Schema):
    content: str = ""
    git_url: str = Field(default="", max_length=500)
    file_path: str = Field(default="", max_length=500)
    ref: str = Field(default="", max_length=120)
    filename: str = Field(default="", max_length=255)
    slug: str = Field(default="", max_length=120)
    name: str = Field(default="", max_length=200)
    version: str = Field(default="", max_length=64)
    dry_run: bool = False


class CheckCatalogOut(Schema):
    id: UUID
    slug: str
    name: str
    version: str = ""
    description: str = ""
    source_type: str
    source_url: str = ""
    source_path: str = ""
    source_ref: str = ""
    section_count: int = 0
    item_count: int = 0
    mandatory_rule_count: int = 0
    sections: List[dict[str, Any]] = Field(default_factory=list)
    mandatory_rules: List[dict[str, Any]] = Field(default_factory=list)
    markdown_content: str = ""
    is_active: bool = True
    created_at: datetime
    updated_at: datetime


class CheckCatalogImportOut(Schema):
    created: bool
    updated: bool
    dry_run: bool = False
    catalog_id: Optional[UUID] = None
    slug: str
    name: str
    version: str = ""
    section_count: int = 0
    item_count: int = 0
    mandatory_rule_count: int = 0
