from __future__ import annotations

from pathlib import Path

from django.db import models

from sistema_django import paths


class Sphere(models.Model):
    """Гиперчат: сфера жизни или гиперчат менеджера."""

    class Kind(models.TextChoices):
        PENDING = "pending", "ждёт ответа владельца"
        SPHERE = "sphere", "сфера"
        MANAGER = "manager", "менеджер"
        IGNORED = "ignored", "не используется"

    chat_id = models.BigIntegerField("ID чата", unique=True)
    title = models.CharField("название", max_length=255)
    kind = models.CharField("тип", max_length=16, choices=Kind.choices, default=Kind.PENDING)
    slug = models.SlugField("папка", max_length=64, unique=True, null=True, blank=True)
    question_message_id = models.BigIntegerField(null=True, blank=True)
    guest_name = models.CharField("гость", max_length=64, blank=True, default="")
    guest_user_ids = models.JSONField("Telegram ID гостей", default=list, blank=True)
    guest_names = models.JSONField("имена гостей", default=dict, blank=True)
    shared = models.BooleanField("общая", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "гиперчат"
        verbose_name_plural = "гиперчаты"

    def __str__(self) -> str:
        return f"{self.title} ({self.get_kind_display()})"

    @property
    def is_guest(self) -> bool:
        return bool(self.guest_name)

    def folder(self) -> Path:
        if self.kind == self.Kind.MANAGER:
            return paths.manager_dir()
        if not self.slug:
            raise ValueError("у сферы ещё нет папки")
        return (paths.guests_dir() if self.is_guest else paths.spheres_dir()) / self.slug


class Topic(models.Model):
    """Тема внутри гиперчата."""

    GENERAL_THREAD = 0
    GENERAL_SLUG = "general"

    sphere = models.ForeignKey(Sphere, on_delete=models.CASCADE, related_name="topics")
    thread_id = models.BigIntegerField("ID темы", default=GENERAL_THREAD)
    title = models.CharField("название", max_length=255)
    slug = models.SlugField("папка агента", max_length=64, blank=True, default="")
    model_key = models.CharField("модель", max_length=64, blank=True, default="")
    reasoning_effort = models.CharField("сила размышлений", max_length=16, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "тема"
        verbose_name_plural = "темы"
        constraints = [models.UniqueConstraint(fields=["sphere", "thread_id"], name="uniq_topic_thread")]

    def __str__(self) -> str:
        return f"{self.sphere.title} / {self.title}"

    @property
    def telegram_thread(self) -> int | None:
        """message_thread_id для отправки (None — тема General)."""
        return None if self.thread_id == self.GENERAL_THREAD else self.thread_id

    @property
    def is_general(self) -> bool:
        """Тема General: главная тема гиперчата, её нельзя удалить."""
        return self.thread_id == self.GENERAL_THREAD

    def agent_dir(self) -> Path:
        """Папка агента темы: <папка гиперчата>/agents/<slug>/."""
        if not self.slug:
            raise ValueError("у темы ещё нет папки агента")
        return self.sphere.folder() / "agents" / self.slug
