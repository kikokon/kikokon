from typing import List
from django.db.models import Avg, Count
from ninja import Router

from apps.pulse.models import TeamPulseFeedback
from apps.pulse.schemas import TeamPulseIn, TeamPulseOut, TeamPulseSummaryOut
from config.auth import ROLES_ALL_WRITE, allow_roles

router = Router()


@router.get("", response=List[TeamPulseOut])
def list_pulse_feedbacks(request):
    """List team pulse feedback entries."""
    return list(TeamPulseFeedback.objects.all()[:50])


@router.post("", response={201: TeamPulseOut})
@allow_roles(ROLES_ALL_WRITE)
def submit_pulse_feedback(request, payload: TeamPulseIn):
    """Record friction feedback in AI-assisted workflows."""
    sentiment = 'NEUTRAL'
    if payload.friction_score <= 2:
        sentiment = 'POSITIVE'
    elif payload.friction_score >= 4:
        sentiment = 'CRITICAL'

    feedback = TeamPulseFeedback.objects.create(
        submitter_role=payload.submitter_role,
        friction_score=max(1, min(5, payload.friction_score)),
        category=payload.category,
        feedback_notes=payload.feedback_notes,
        ai_sentiment=sentiment,
    )
    return 201, feedback


@router.get("/summary", response=TeamPulseSummaryOut)
def get_pulse_summary(request):
    """Aggregate statistics for friction and AI adoption."""
    qs = TeamPulseFeedback.objects.all()
    total = qs.count()
    avg_score = qs.aggregate(Avg('friction_score'))['friction_score__avg'] or 0.0

    role_counts = {item['submitter_role']: item['count'] for item in qs.values('submitter_role').annotate(count=Count('id'))}
    cat_counts = {item['category']: item['count'] for item in qs.values('category').annotate(count=Count('id'))}

    recent = list(qs[:5])

    return {
        "total_entries": total,
        "average_friction": round(avg_score, 2),
        "role_distribution": role_counts,
        "category_distribution": cat_counts,
        "recent_entries": recent,
    }
