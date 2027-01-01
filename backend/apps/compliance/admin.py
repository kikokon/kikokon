from django.contrib import admin

from .models import CheckCatalog, DataProcessingRecord, SecurityAlert

admin.site.register(DataProcessingRecord)
admin.site.register(SecurityAlert)
admin.site.register(CheckCatalog)
