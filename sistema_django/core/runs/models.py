from __future__ import annotations

from django.db import models

from core.spheres.models import Sphere, Topic


class ProcessedUpdate(models.Model):
    """Дедупликация: повторная доставка того же update_id ничего не запускает."""

    update_id = models.BigIntegerField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class TopicSession(models.Model):
    """Сессия разговора в теме: окно сообщений + сводка сжатой части (раздел 6.3)."""

    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="sessions")
    is_active = models.BooleanField(default=True)
    summary = models.TextField(blank=True, default="")
    summary_at = models.DateTimeField(null=True, blank=True)
    compacted_messages = models.IntegerField(default=0)
    compact_failed_window = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "сессия"
        verbose_name_plural = "сессии"
        constraints = [models.UniqueConstraint(
            fields=["topic"], condition=models.Q(is_active=True), name="one_active_session_per_topic")]


class SessionMessage(models.Model):
    """Сообщение в окне сессии. Только текст; медиа не хранятся."""

    class Role(models.TextChoices):
        USER = "user", "пользователь"
        ASSISTANT = "assistant", "агент"

    session = models.ForeignKey(TopicSession, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=16, choices=Role.choices)
    telegram_message_id = models.BigIntegerField(null=True, blank=True)
    text = models.TextField()
    sent_at = models.DateTimeField("отправлено в Telegram", null=True, blank=True)
    forwarded_from = models.TextField("переслано от", blank=True, default="")
    from_agent = models.TextField("от агента", blank=True, default="")
    author = models.CharField("автор", max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    @property
    def time(self):
        """Когда сообщение написано: время из Telegram, для старых записей — время сохранения."""
        return self.sent_at or self.created_at


class TaskRun(models.Model):
    """Один ответ агента (или служебный запуск)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "в очереди"
        RUNNING = "running", "выполняется"
        COMPLETED = "completed", "готово"
        FAILED = "failed", "ошибка"
        CANCELLED = "cancelled", "отменён"
        INTERRUPTED = "interrupted", "прерван перезапуском"

    class Kind(models.TextChoices):
        ANSWER = "answer", "ответ"
        INTRO = "intro", "знакомство в новой теме"
        COMPACT = "compact", "сжатие разговора"
        ASK = "ask", "вопрос от другого агента"
        EMOJI = "emoji", "описание пака смайлов"

    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="runs")
    parent_run = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.ANSWER)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    input_message_ids = models.JSONField(default=list, blank=True)
    input_media = models.JSONField(default=list, blank=True)
    model = models.CharField(max_length=64, blank=True, default="")
    reasoning_effort = models.CharField(max_length=16, blank=True, default="")
    error_kind = models.CharField(max_length=32, blank=True, default="")
    error_text = models.TextField(blank=True, default="")
    sent_message_ids = models.JSONField(default=list, blank=True)
    memory_changes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.IntegerField(null=True, blank=True)

    class Meta:
        verbose_name = "запуск"
        verbose_name_plural = "запуски"
        ordering = ["-created_at"]


class UsageRecord(models.Model):
    """Расход на один вызов модели (раздел 6.6)."""

    class Source(models.TextChoices):
        REPORTED = "reported", "точно (от Codex)"
        ESTIMATED = "estimated", "оценка"

    run = models.ForeignKey(TaskRun, null=True, on_delete=models.SET_NULL, related_name="usage")
    sphere = models.ForeignKey(Sphere, null=True, on_delete=models.SET_NULL)
    topic = models.ForeignKey(Topic, null=True, on_delete=models.SET_NULL)
    agent_kind = models.CharField(max_length=16)
    model = models.CharField(max_length=64)
    input_tokens = models.IntegerField(default=0)
    cached_input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    reasoning_tokens = models.IntegerField(default=0)
    source = models.CharField(max_length=16, choices=Source.choices)
    duration_ms = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "расход"
        verbose_name_plural = "расход"
        ordering = ["-created_at"]
