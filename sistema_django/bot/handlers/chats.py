"""Гиперчаты и темы: бота добавили в группу, выбор вида гиперчата, новые и переименованные темы."""
from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message

from core.spheres import services
from core.spheres.models import Sphere, Topic
from sistema_django.config import Settings

from .. import keyboards, texts
from ..runner import Runner

if TYPE_CHECKING:
    from .messages import MessageGroups

ACTIVE = (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR)


def router() -> Router:
    r = Router(name="chats")
    r.my_chat_member.register(on_added)
    r.callback_query.register(on_chat_kind, F.data.startswith("chat:"))
    r.message.register(on_chat_renamed, F.new_chat_title)
    r.message.register(on_topic_created, F.forum_topic_created)
    r.message.register(on_topic_edited, F.forum_topic_edited)
    return r


async def ask_chat_kind(bot: Bot, chat_id: int, title: str, is_admin: bool | None = None) -> None:
    """Спросить владельца, чем будет новый гиперчат (нужны форум и права администратора)."""
    sphere = await services.register_pending_chat(chat_id, title)
    if sphere.kind != Sphere.Kind.PENDING or sphere.question_message_id:
        return
    chat = await bot.get_chat(chat_id)
    if not chat.is_forum:
        await bot.send_message(chat_id, texts.NEED_FORUM)
        return
    if is_admin is None:
        me = await bot.get_chat_member(chat_id, bot.id)
        is_admin = me.status == ChatMemberStatus.ADMINISTRATOR
    if not is_admin:
        await bot.send_message(chat_id, texts.NEED_ADMIN)
        return
    msg = await bot.send_message(chat_id, texts.ASK_CHAT_KIND.format(title=title),
                                 reply_markup=keyboards.chat_kind(chat_id))
    sphere.question_message_id = msg.message_id
    await sphere.asave(update_fields=["question_message_id"])


async def late_registration(message: Message, bot: Bot) -> Topic | None:
    """Сообщение в незнакомом гиперчате или в теме, созданной до добавления бота."""
    sphere = await Sphere.objects.filter(chat_id=message.chat.id).afirst()
    if sphere is None:
        await ask_chat_kind(bot, message.chat.id, message.chat.title or "Без названия")
        return None
    if sphere.kind == Sphere.Kind.PENDING:
        await message.reply(texts.NOT_REGISTERED)
        return None
    if sphere.kind == Sphere.Kind.IGNORED or not message.message_thread_id:
        return None
    origin = message.reply_to_message
    title = (origin.forum_topic_created.name
             if origin is not None and origin.forum_topic_created else f"Тема {message.message_thread_id}")
    return await services.topic_created(message.chat.id, message.message_thread_id, title)


async def on_added(event: ChatMemberUpdated, bot: Bot, settings: Settings) -> None:
    chat, status = event.chat, event.new_chat_member.status
    if status not in ACTIVE or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if not settings.is_owner(event.from_user.id):
        known = await Sphere.objects.filter(
            chat_id=chat.id, kind__in=[Sphere.Kind.SPHERE, Sphere.Kind.MANAGER]).aexists()
        if not known:
            await bot.leave_chat(chat.id)
        return
    if chat.type == ChatType.GROUP:
        await bot.send_message(chat.id, texts.NEED_FORUM)
        return
    await ask_chat_kind(bot, chat.id, chat.title or "Без названия", is_admin=status == ChatMemberStatus.ADMINISTRATOR)


async def on_chat_kind(cb: CallbackQuery, bot: Bot) -> None:
    _, kind, chat_id_s = cb.data.split(":")
    chat_id = int(chat_id_s)
    if cb.message is None or cb.message.chat.id != chat_id:
        await cb.answer()
        return
    res = await services.set_chat_kind(chat_id, kind)
    if res.error == "manager_exists":
        await cb.answer(texts.MANAGER_EXISTS, show_alert=True)
        return
    await cb.answer()
    if res.sphere.kind == Sphere.Kind.IGNORED:
        await cb.message.edit_text(texts.CHAT_DECLINED)
        await bot.leave_chat(chat_id)
    elif res.sphere.kind == Sphere.Kind.SPHERE:
        await cb.message.edit_text(texts.SPHERE_READY.format(title=res.sphere.title))
    elif res.sphere.kind == Sphere.Kind.MANAGER:
        await cb.message.edit_text(texts.MANAGER_READY)


async def on_chat_renamed(message: Message) -> None:
    await services.rename_chat(message.chat.id, message.new_chat_title)


async def on_topic_created(message: Message, runner: Runner, groups: MessageGroups) -> None:
    topic = await services.topic_created(message.chat.id, message.message_thread_id,
                                         message.forum_topic_created.name)
    if topic is not None:
        runner.introduce(topic, buffered=groups.has_pending)


async def on_topic_edited(message: Message) -> None:
    if message.forum_topic_edited.name and message.message_thread_id:
        await services.rename_topic(message.chat.id, message.message_thread_id, message.forum_topic_edited.name)
