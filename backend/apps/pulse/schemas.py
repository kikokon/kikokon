from datetime import datetime
from typing import List, Dict, Any, Optional
from uuid import UUID
from ninja import Schema


class TeamPulseIn(Schema):
    submitter_role: str = "DEVELOPER"
    friction_score: int = 2
    category: str = "AI_PROMPT_DRIFT"
    feedback_notes: str


class TeamPulseOut(Schema):
    id: UUID
    submitter_role: str
    friction_score: int
    category: str
    feedback_notes: str
    ai_sentiment: str
    created_at: datetime


class TeamPulseSummaryOut(Schema):
    total_entries: int
    average_friction: float
    role_distribution: Dict[str, int]
    category_distribution: Dict[str, int]
    recent_entries: List[TeamPulseOut]
