"""Локальный кабинет: состояние бота и статистика без доступа к тексту переписки."""
from __future__ import annotations

import subprocess
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.decorators import user_passes_test
from django.contrib.auth.forms import AuthenticationForm
from django.core.paginator import Paginator
from django.db.models import Count, Prefetch, Q, Sum
from django.db.models.functions import TruncDate
from django.forms import ValidationError
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from core.process_env import clean_env
from core.runs.models import TaskRun, UsageRecord
from core.spheres.models import Sphere, Topic
from sistema_django.config import ConfigError, load_settings

owner_only = user_passes_test(lambda user: user.is_active and user.is_superuser)
ACTIVE_SPHERES = (Sphere.Kind.SPHERE, Sphere.Kind.MANAGER)


class OwnerLoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_superuser:
            raise ValidationError("В кабинет может войти только владелец.", code="owner_only")


def _load_config():
    try:
        return load_settings()
    except ConfigError:
        return None


def _local_zone() -> ZoneInfo:
    config = _load_config()
    return ZoneInfo(config.owner.timezone if config else "Europe/Moscow")


def _active_spheres():
    return Sphere.objects.filter(kind__in=ACTIVE_SPHERES)


def _runs():
    return TaskRun.objects.select_related("topic__sphere").order_by("-created_at", "-pk")


def _usage_totals(query):
    return query.annotate(
        calls=Count("pk"), input=Sum("input_tokens"), cached=Sum("cached_input_tokens"),
        output=Sum("output_tokens"),
    )


@never_cache
@require_safe
@owner_only
def overview(request):
    zone = _local_zone()
    with timezone.override(zone):
        today = timezone.localdate()
        totals = UsageRecord.objects.filter(created_at__date=today).aggregate(
            calls=Count("pk"), input=Sum("input_tokens", default=0), output=Sum("output_tokens", default=0),
            estimates=Count("pk", filter=Q(source=UsageRecord.Source.ESTIMATED)),
        )
        codex_status, _, codex_state = _codex_status(_load_config())
        return render(request, "dashboard/overview.html", {
            "sphere_count": _active_spheres().count(),
            "topic_count": Topic.objects.filter(sphere__kind__in=ACTIVE_SPHERES).count(),
            "active_count": TaskRun.objects.filter(status__in=(TaskRun.Status.QUEUED, TaskRun.Status.RUNNING)).count(),
            "totals": totals,
            "recent_runs": _runs()[:8],
            "codex_status": codex_status,
            "codex_state": codex_state,
        })


@never_cache
@require_safe
@owner_only
def agents(request):
    topics = Topic.objects.order_by("thread_id")
    spheres = list(_active_spheres().prefetch_related(Prefetch("topics", queryset=topics)).order_by("title"))
    for sphere in spheres:
        try:
            in_topics = {t.slug for t in sphere.topics.all() if t.slug}
            folder = sphere.folder() / "agents"
            sphere.orphans = sorted(p.name for p in folder.iterdir() if p.is_dir() and not p.is_symlink()
                                    and not p.name.startswith((".", "_")) and p.name not in in_topics)
        except (OSError, ValueError):
            sphere.orphans = []
        for topic in sphere.topics.all():
            chat_id = str(sphere.chat_id)
            topic.telegram_url = (
                f"https://t.me/c/{chat_id[4:]}/{topic.thread_id}"
                if chat_id.startswith("-100") and topic.thread_id else ""
            )
    return render(request, "dashboard/agents.html", {"spheres": spheres})


@never_cache
@require_safe
@owner_only
def runs(request):
    rows = _runs()
    status = request.GET.get("status", "")
    if status in TaskRun.Status.values:
        rows = rows.filter(status=status)
    paginator = Paginator(rows, 30)
    with timezone.override(_local_zone()):
        return render(request, "dashboard/runs.html", {
            "page": paginator.get_page(request.GET.get("page")), "status": status,
            "statuses": TaskRun.Status.choices,
        })


@never_cache
@require_safe
@owner_only
def usage(request):
    zone = _local_zone()
    days = 7 if request.GET.get("days") == "7" else 30
    with timezone.override(zone):
        since = timezone.localdate() - timedelta(days=days - 1)
        records = UsageRecord.objects.filter(created_at__date__gte=since).order_by()
        daily = _usage_totals(records.annotate(day=TruncDate("created_at", tzinfo=zone))
                             .values("day", "source")).order_by("-day", "source")
        by_agent = list(_usage_totals(records.values(
            "sphere_id", "topic_id", "sphere__title", "topic__title", "agent_kind", "model", "source",
        )).order_by("sphere__title", "topic__title", "model", "source"))
        labels = {"project": "проект", "specialist": "специалист", "manager": "менеджер",
                  "general": "General", "agent": "агент"}
        for row in by_agent:
            row["agent_label"] = labels.get(row["agent_kind"], row["agent_kind"])
        return render(request, "dashboard/usage.html", {
            "daily": daily, "by_agent": by_agent, "days": days, "zone": str(zone),
        })


def _codex_status(config):
    if config is None:
        return "Настройки не найдены или содержат ошибку", "", "unknown"
    try:
        binary = config.codex.resolved_binary()
        env = clean_env()
        version = subprocess.run([binary, "--version"], capture_output=True, text=True,
                                 timeout=4, env=env, check=False)
        result = subprocess.run([binary, "login", "status"], capture_output=True, text=True,
                                timeout=4, env=env, check=False)
    except ConfigError:
        return "Codex CLI не найден", "", "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "Не удалось проверить вход", "", "unknown"
    release = version.stdout.strip().splitlines()[0] if version.returncode == 0 and version.stdout.strip() else ""
    output = (result.stdout + result.stderr).lower()
    if result.returncode == 0 and "logged in using chatgpt" in output:
        return "Вход через ChatGPT выполнен", release, "ok"
    if "not logged in" in output:
        return "Вход не выполнен", release, "warn"
    if result.returncode == 0:
        return "Вход не через ChatGPT", release, "warn"
    return "Не удалось проверить вход", release, "unknown"


@never_cache
@require_safe
@owner_only
def models(request):
    config = _load_config()
    status, version, state = _codex_status(config)
    return render(request, "dashboard/models.html", {
        "status": status, "version": version, "state": state, "codex": config.codex if config else None,
    })
