from django.contrib import admin
from .models import Project, ProjectStage


# Verschlüsselte Zugangsdaten nie im Admin zeigen oder bearbeiten (TW-177).
STAGE_SECRET_FIELDS = ("apex_password_enc", "apex_wallet_enc", "apex_wallet_password_enc", "apex_test_password_enc")


class ProjectStageInline(admin.TabularInline):
    model = ProjectStage
    extra = 1
    exclude = STAGE_SECRET_FIELDS


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ['name', 'status', 'is_self', 'created_at']
    inlines = [ProjectStageInline]


@admin.register(ProjectStage)
class ProjectStageAdmin(admin.ModelAdmin):
    list_display = ['name', 'project', 'stage_type', 'role', 'deploy_kind', 'is_active', 'is_current']
    exclude = STAGE_SECRET_FIELDS
