"""Логика регистрации гиперчатов и тем — без зависимости от aiogram (её тестируем напрямую)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from asgiref.sync import sync_to_async
from django.db import IntegrityError

from sistema_django import paths

from . import files
from .models import Sphere, Topic
from .slugs import slugify, unique_slug

OWNER_AUTHOR = "Владелец"


async def register_pending_chat(chat_id: int, title: str) -> Sphere:
    sphere, created = await Sphere.objects.aget_or_create(chat_id=chat_id, defaults={"title": title})
    if not created and sphere.kind == Sphere.Kind.IGNORED:
        sphere.kind = Sphere.Kind.PENDING
        sphere.title = title
        await sphere.asave(update_fields=["kind", "title"])
    return sphere


@dataclass
class ChatKindResult:
    sphere: Sphere
    error: str | None = None


async def set_chat_kind(chat_id: int, kind: str) -> ChatKindResult:
    sphere = await Sphere.objects.aget(chat_id=chat_id)
    if sphere.kind in (Sphere.Kind.SPHERE, Sphere.Kind.MANAGER):
        return ChatKindResult(sphere)

    if kind == Sphere.Kind.IGNORED:
        sphere.kind = Sphere.Kind.IGNORED
        await sphere.asave(update_fields=["kind"])
        return ChatKindResult(sphere)

    if kind == Sphere.Kind.MANAGER:
        if await Sphere.objects.filter(kind=Sphere.Kind.MANAGER).exclude(pk=sphere.pk).aexists():
            return ChatKindResult(sphere, "manager_exists")
        sphere.kind = Sphere.Kind.MANAGER
        await sphere.asave(update_fields=["kind"])
        await asyncio.to_thread(files.ensure_base_dirs)
        await _ensure_general_topic(sphere)
        return ChatKindResult(sphere)

    taken = {s async for s in Sphere.objects.exclude(slug=None).values_list("slug", flat=True)}
    taken |= await asyncio.to_thread(files.existing_slugs, paths.spheres_dir())
    taken |= await asyncio.to_thread(files.existing_slugs, paths.guests_dir())
    sphere.slug = unique_slug(slugify(sphere.title, "sphere"), taken | {"manager"})
    sphere.kind = Sphere.Kind.SPHERE
    await sphere.asave(update_fields=["slug", "kind"])
    await asyncio.to_thread(files.create_sphere, sphere.slug, sphere.title)
    await _ensure_general_topic(sphere)
    return ChatKindResult(sphere)


async def _ensure_general_topic(sphere: Sphere) -> Topic:
    topic, _ = await Topic.objects.aget_or_create(
        sphere=sphere, thread_id=Topic.GENERAL_THREAD, defaults={"title": "General"})
    topic.sphere = sphere
    await ensure_agent(topic)
    return topic


async def add_guest(chat_id: int, user_id: int, name: str) -> Sphere | None:
    """/guest: пустить человека в сферу. Сфера становится гостевой: её папка переезжает из памяти
    владельца в sistema_data/guests/, менеджер её больше не видит. Второй гость делает сферу
    общей: агент видит, кто из них написал. None — это не сфера."""
    sphere = await Sphere.objects.filter(chat_id=chat_id, kind=Sphere.Kind.SPHERE).afirst()
    if sphere is None:
        return None
    if not sphere.is_guest:
        source = sphere.folder()
        sphere.guest_name = name
        target = sphere.folder()
        if source.exists():
            if target.exists():
                raise FileExistsError(f"{target} уже существует")
            # Файлы прежних разговоров владельца гостю не переходят (память агентов — переходит).
            await asyncio.to_thread(files.drop_topic_files, source)
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(source.rename, target)
    if user_id not in sphere.guest_user_ids:
        sphere.guest_user_ids = [*sphere.guest_user_ids, user_id]
    sphere.guest_names = {**sphere.guest_names, str(user_id): name}
    if sphere.guest_user_ids == [user_id]:
        sphere.guest_name = name
    else:
        sphere.shared = True
    await sphere.asave(update_fields=["guest_name", "guest_user_ids", "guest_names", "shared"])
    return sphere


async def message_author(sphere: Sphere, user_id: int, first_name: str, *, owner: bool) -> str:
    """Кто написал в гостевой сфере. Сообщение владельца делает сферу общей: дальше агент
    различает его и гостей. Вне гостевых сфер пишет только владелец — автор не нужен."""
    if not sphere.is_guest:
        return ""
    if not owner:
        return sphere.guest_names.get(str(user_id)) or first_name or "Гость"
    if not sphere.shared:
        sphere.shared = True
        await Sphere.objects.filter(pk=sphere.pk).aupdate(shared=True)
    return OWNER_AUTHOR


async def is_guest_of(chat_id: int, user_id: int) -> bool:
    return await Sphere.objects.filter(chat_id=chat_id, kind=Sphere.Kind.SPHERE,
                                       guest_user_ids__contains=[user_id]).aexists()


async def rename_chat(chat_id: int, title: str) -> None:
    await Sphere.objects.filter(chat_id=chat_id).aupdate(title=title)


async def find_topic(chat_id: int, thread_id: int | None) -> Topic | None:
    tid = thread_id or Topic.GENERAL_THREAD
    return await Topic.objects.select_related("sphere").filter(
        sphere__chat_id=chat_id, thread_id=tid).afirst()


async def topic_created(chat_id: int, thread_id: int, title: str) -> Topic | None:
    """Новая тема в Telegram — новый агент гиперчата. Папку агента создаёт ensure_agent."""
    sphere = await Sphere.objects.filter(chat_id=chat_id).afirst()
    if sphere is None or sphere.kind not in (Sphere.Kind.SPHERE, Sphere.Kind.MANAGER):
        return None
    try:
        topic, _ = await Topic.objects.aget_or_create(
            sphere=sphere, thread_id=thread_id, defaults={"title": title})
    except IntegrityError:
        topic = await Topic.objects.aget(sphere=sphere, thread_id=thread_id)
    topic.sphere = sphere
    return topic


def _general_role(sphere: Sphere) -> str:
    if sphere.kind == Sphere.Kind.MANAGER:
        return ("Личный менеджер: отвечает на любые вопросы, включая пустяки, и знает, "
                "что происходит во всех сферах.")
    return f"Главный агент сферы «{sphere.title}»: общие вопросы сферы и её сводка status.md."


def ensure_agent_sync(topic: Topic) -> bool:
    """Папка агента темы: выбрать имя папки (если ещё нет) и создать agent.md из шаблона.

    Возвращает True, если агент создан заново (тогда стоит дать ему представиться).
    """
    if not topic.slug:
        topic.slug = Topic.objects.filter(pk=topic.pk).values_list("slug", flat=True).first() or ""
    if not topic.slug:
        if topic.is_general:
            topic.slug = Topic.GENERAL_SLUG
        else:
            taken = files.existing_slugs(topic.sphere.folder() / "agents") | {Topic.GENERAL_SLUG}
            taken |= set(Topic.objects.filter(sphere_id=topic.sphere_id).exclude(pk=topic.pk)
                         .exclude(slug="").values_list("slug", flat=True))
            topic.slug = unique_slug(slugify(topic.title, "agent"), taken)
        topic.save(update_fields=["slug"])
    if topic.is_general:
        return files.create_agent(topic.agent_dir(), "General", _general_role(topic.sphere))
    return files.create_agent(topic.agent_dir(), topic.title)


def ensure_all_agents() -> None:
    """При старте бота: у каждой темы подключённых гиперчатов есть папка агента."""
    for topic in Topic.objects.select_related("sphere").filter(
            sphere__kind__in=(Sphere.Kind.SPHERE, Sphere.Kind.MANAGER)):
        ensure_agent_sync(topic)


_agent_lock = asyncio.Lock()


async def ensure_agent(topic: Topic) -> bool:
    if topic.slug and await asyncio.to_thread(files.agent_file(topic.agent_dir()).exists):
        return False
    async with _agent_lock:
        return await sync_to_async(ensure_agent_sync)(topic)


async def rename_topic(chat_id: int, thread_id: int, title: str) -> None:
    await Topic.objects.filter(sphere__chat_id=chat_id, thread_id=thread_id).aupdate(title=title)


async def delete_topic(topic: Topic) -> Path | None:
    """/delete: убрать тему из SISTEMA. Папка агента уходит в agents/_archive/.

    Вместе с темой удаляются её история разговора и запуски; учёт расхода остаётся.
    """
    archived = None
    if topic.slug:
        await asyncio.to_thread(files.drop_topic_files, topic.agent_dir())
    if topic.slug and not topic.is_general:
        archived = await asyncio.to_thread(files.archive, topic.agent_dir())
    await topic.adelete()
    return archived
