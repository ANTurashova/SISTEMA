from django.contrib import admin

from .models import Sphere, Topic


class ReadOnlyAdmin(admin.ModelAdmin):
    """Сайт — только просмотр (раздел 9)."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Sphere)
class SphereAdmin(ReadOnlyAdmin):
    list_display = ("title", "kind", "slug", "chat_id", "created_at")
    list_filter = ("kind",)


@admin.register(Topic)
class TopicAdmin(ReadOnlyAdmin):
    list_display = ("title", "sphere", "slug", "model_key", "thread_id", "created_at")
    list_filter = ("sphere",)
