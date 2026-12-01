"""Команды в гиперчатах (/help, /stop, /new, /compact, /status, /delete, /guest), личка бота и кнопка
подтверждения изменений в Календаре."""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from bot import calendar, tracker
from bot.integrations.models import PendingAction
from core.spheres import services
from core.spheres.models import Topic
from sistema_django import paths
from sistema_django.config import Settings

from .. import keyboards, texts
from ..runner import Runner
from .common import topic_from_callback
from .messages import MessageGroups
from .models import model_label

log = logging.getLogger(__name__)


def router() -> Router:
    r = Router(name="commands")
    private = F.chat.type == ChatType.PRIVATE
    r.message.register(on_start_private, CommandStart(), private)
    r.message.register(on_help_private, Command("help"), private)
    r.message.register(on_private_other, private)
    own = ~F.forward_origin
    r.message.register(on_help, Command("help"), own)
    r.message.register(on_stop, Command("stop"), own)
    r.message.register(on_new, Command("new"), own)
    r.message.register(on_compact, Command("compact"), own)
    r.message.register(on_status, Command("status"), own)
    r.message.register(on_delete, Command("delete"), own)
    r.callback_query.register(on_delete_confirm, F.data.startswith("del:"))
    r.message.register(on_guest, Command("guest"), own)
    r.callback_query.register(on_action_confirm, F.data.startswith("act:"))
    return r


async def on_start_private(message: Message) -> None:
    await message.answer(texts.START_PRIVATE)


async def on_help_private(message: Message) -> None:
    await message.answer(texts.HELP + texts.HELP_PRIVATE, parse_mode="HTML")


async def on_private_other(message: Message) -> None:
    return None


async def on_help(message: Message) -> None:
    await message.reply(texts.HELP, parse_mode="HTML")


async def on_stop(message: Message, runner: Runner, groups: MessageGroups) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    buffered = groups.cancel(topic.id)
    stopped = await runner.stop(topic.id)
    await message.reply(texts.STOPPED if stopped or buffered else texts.NOTHING_TO_STOP)


async def on_new(message: Message, runner: Runner, groups: MessageGroups) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    groups.cancel(topic.id)
    await runner.reset(topic.id)
    await message.reply(texts.NEW_CONVERSATION)


async def on_compact(message: Message, runner: Runner) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    if runner.is_busy(topic.id) or runner.queue_len(topic.id):
        await message.reply(texts.COMPACT_WAITING)
    if await runner.compact(topic) == 0:
        await message.reply(texts.COMPACT_NOTHING)


async def on_status(message: Message, runner: Runner, settings: Settings) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    busy = "да" if runner.is_busy(topic.id) else "нет"
    if runner.queue_len(topic.id):
        busy += f", в очереди: {runner.queue_len(topic.id)}"
    folder = f"agents/{topic.slug}/" if topic.slug else "ещё нет"
    await message.reply(texts.STATUS.format(topic=topic.title, folder=folder, sphere=topic.sphere.title, busy=busy,
                                            model=await asyncio.to_thread(model_label, settings, topic)))


async def on_delete(message: Message) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    if topic.is_general:
        await message.reply(texts.DELETE_GENERAL)
        return
    what = texts.DELETE_WHAT_AGENT if topic.slug else texts.DELETE_WHAT_PLAIN
    await message.reply(texts.DELETE_CONFIRM.format(title=topic.title, what=what),
                        reply_markup=keyboards.delete_confirm(topic.id))


async def on_delete_confirm(cb: CallbackQuery, bot: Bot, runner: Runner, groups: MessageGroups) -> None:
    _, answer, topic_id = cb.data.split(":")
    topic = await topic_from_callback(cb, int(topic_id))
    await cb.answer()
    if topic is None:
        return
    if answer != "yes":
        await cb.message.edit_text(texts.DELETE_CANCELLED)
        return
    groups.cancel(topic.id)
    title, chat_id, thread = topic.title, topic.sphere.chat_id, topic.thread_id
    archived = await runner.remove_topic(topic)
    note = texts.DELETE_ARCHIVED.format(path=paths.shown(archived)) if archived is not None else ""
    try:
        await bot.delete_forum_topic(chat_id, thread)
        await bot.send_message(chat_id, texts.DELETE_DONE.format(title=title, archived=note))
    except Exception as exc:
        log.warning("delete_forum_topic failed: %s", exc)
        await cb.message.edit_text(texts.DELETE_TOPIC_MANUAL.format(title=title, archived=note))


async def on_guest(message: Message, command: CommandObject, runner: Runner, settings: Settings) -> None:
    """Ответом на сообщение человека: пустить его в эту сферу (она станет гостевой)."""
    if not settings.is_owner(message.from_user.id):
        return
    origin = message.reply_to_message
    target = origin.from_user if origin is not None and origin.forum_topic_created is None else None
    if target is None or target.is_bot or settings.is_owner(target.id):
        await message.reply(texts.GUEST_USAGE)
        return
    name = (command.args or "").strip()[:64] or target.first_name or "Гость"
    topic_ids = [t async for t in Topic.objects.filter(sphere__chat_id=message.chat.id).values_list("pk", flat=True)]
    if any(runner.is_busy(t) for t in topic_ids):
        await message.reply(texts.GUEST_WAITING)
    try:
        async with runner.paused(topic_ids):
            sphere = await services.add_guest(message.chat.id, target.id, name)
    except FileExistsError as exc:
        await message.reply(texts.GUEST_FOLDER_EXISTS.format(path=exc))
        return
    if sphere is None:
        await message.reply(texts.GUEST_NOT_SPHERE)
        return
    added = texts.GUEST_ADDED_SHARED if sphere.shared else texts.GUEST_ADDED
    await message.reply(added.format(name=name, title=sphere.title))


async def on_action_confirm(cb: CallbackQuery, runner: Runner, settings: Settings) -> None:
    """Кнопка под предложением агента изменить календарь или Трекер: только теперь идём в сервис."""
    _, answer, action_id = cb.data.split(":")
    if not settings.is_owner(cb.from_user.id):
        await cb.answer(texts.ACTION_FOREIGN, show_alert=True)
        return
    action = await PendingAction.objects.select_related("topic__sphere").filter(pk=int(action_id)).afirst()
    if action is None or cb.message is None or action.topic.sphere.chat_id != cb.message.chat.id:
        await cb.answer()
        return
    if action.status != PendingAction.Status.PENDING:
        await cb.answer(texts.ACTION_DONE_ALREADY)
        return
    await cb.answer()
    decide = tracker.decide if action.service == tracker.SERVICE else calendar.decide
    _, text = await decide(runner.integrations, action.pk, answer == "yes")
    if not text:
        return
    try:
        await cb.message.edit_text(text, disable_web_page_preview=True)
    except Exception as exc:
        log.warning("edit after action failed: %s", exc)
