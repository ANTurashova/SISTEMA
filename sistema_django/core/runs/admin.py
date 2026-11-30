from django.contrib import admin

from core.spheres.admin import ReadOnlyAdmin

from .models import TaskRun, UsageRecord


@admin.register(TaskRun)
class TaskRunAdmin(ReadOnlyAdmin):
    list_display = ("id", "topic", "kind", "status", "model", "reasoning_effort", "duration_ms",
                    "error_kind", "created_at")
    list_filter = ("status", "kind", "topic__sphere")


@admin.register(UsageRecord)
class UsageRecordAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "sphere", "topic", "agent_kind", "model", "input_tokens",
                    "cached_input_tokens", "output_tokens", "source")
    list_filter = ("sphere", "model", "source")
