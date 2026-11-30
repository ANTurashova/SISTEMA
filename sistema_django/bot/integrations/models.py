from django.db import models

from core.spheres.models import Topic


class PendingAction(models.Model):
    """Изменение во внешнем сервисе, которое агент предложил, а пользователь ещё не подтвердил кнопкой."""

    class Kind(models.TextChoices):
        CREATE = "create", "создать"
        UPDATE = "update", "изменить"
        DELETE = "delete", "удалить"
        TRANSITION = "transition", "сменить статус"
        COMMENT = "comment", "комментарий"

    class Status(models.TextChoices):
        PENDING = "pending", "ждёт кнопки"
        RUNNING = "running", "выполняется"
        DONE = "done", "сделано"
        CANCELLED = "cancelled", "отменено"
        FAILED = "failed", "ошибка"

    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="pending_actions")
    service = models.CharField(max_length=32, default="calendar")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    payload = models.JSONField(default=dict)
    preview = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    message_id = models.BigIntegerField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        verbose_name = "действие во внешнем сервисе"
        verbose_name_plural = "действия во внешних сервисах"
