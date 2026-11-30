"""/model: модель и сила размышлений темы; кнопки под ошибкой модели — повтор на другой модели."""
from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.llm import catalog
from core.spheres import services
from core.spheres.models import Topic
from sistema_django.config import Settings

from .. import keyboards, texts
from ..runner import Runner
from .common import topic_from_callback


def router() -> Router:
    r = Router(name="models")
    r.message.register(on_model, Command("model"), ~F.forward_origin)
    r.callback_query.register(on_model_chosen, F.data.startswith("mdl:"))
    r.callback_query.register(on_effort_chosen, F.data.startswith("eff:"))
    return r


def default_label(settings: Settings) -> tuple[str, str]:
    """Модель по умолчанию: из models.default, если она доступна, иначе Codex."""
    m = settings.models
    choice = catalog.resolve(m.default)
    if choice is not None and (choice.provider != "claude" or catalog.claude_logged_in()):
        return choice.label, texts.EFFORT_LABELS[m.default_effort]
    c = settings.codex
    return c.model, texts.EFFORT_LABELS.get(c.reasoning_effort, c.reasoning_effort)


def model_label(settings: Settings, topic: Topic) -> str:
    if topic.model_key:
        effort = texts.EFFORT_LABELS.get(topic.reasoning_effort or "medium", topic.reasoning_effort)
        return f"{catalog.label_for(topic.model_key)}, {effort}"
    model, effort = default_label(settings)
    return texts.MODEL_DEFAULT_LABEL.format(model=model, effort=effort)


def _who(key: str) -> str:
    """«claude» или «codex:<модель>» из проверки моделей — подпись для пользователя."""
    provider, _, model = key.partition(":")
    if not model:
        return texts.PROVIDER_NAMES[provider]
    choice = catalog.by_model(provider, model)
    return choice.label if choice else model


async def on_model(message: Message, runner: Runner, settings: Settings) -> None:
    topic = await services.find_topic(message.chat.id, message.message_thread_id)
    if topic is None:
        return
    problems = await catalog.refresh()
    choices = await asyncio.to_thread(catalog.choices)
    free = catalog.free_choice()
    if free and runner.health.down().get("codex") == "plan":
        choices.append(free)
    text = texts.MODEL_CHOOSE.format(current=model_label(settings, topic))
    notes = [f"⚠️ {_who(key)}: {why}" for key, why in problems.items()]
    if not any(c.provider == "claude" for c in choices) and "claude" not in problems:
        notes.append(texts.MODEL_NO_CLAUDE)
    if notes:
        text += "\n\n" + "\n".join(notes)
    await message.reply(text, parse_mode="HTML",
                        reply_markup=keyboards.model_choice(topic.id, choices, warn=set(problems)))


async def on_model_chosen(cb: CallbackQuery, settings: Settings) -> None:
    _, key, topic_id, *flag = cb.data.split(":")
    retry = flag == ["r"]
    topic = await topic_from_callback(cb, int(topic_id))
    await cb.answer()
    if topic is None:
        return
    if key == "-":
        topic.model_key, topic.reasoning_effort = "", ""
        await topic.asave(update_fields=["model_key", "reasoning_effort"])
        model, effort = await asyncio.to_thread(default_label, settings)
        await cb.message.edit_text(texts.MODEL_RESET.format(model=model, effort=effort))
        return
    choice = catalog.resolve(key)
    if choice is None:
        await cb.message.edit_text(texts.MODEL_GONE)
        return
    prefix = cb.message.html_text + "\n\n" if retry else ""
    await cb.message.edit_text(prefix + texts.MODEL_CHOOSE_EFFORT.format(model=choice.label), parse_mode="HTML",
                               reply_markup=keyboards.effort_choice(topic.id, choice.key, retry=retry))


async def on_effort_chosen(cb: CallbackQuery, runner: Runner) -> None:
    _, key, effort, topic_id, *flag = cb.data.split(":")
    topic = await topic_from_callback(cb, int(topic_id))
    await cb.answer()
    if topic is None or effort not in catalog.EFFORTS:
        return
    choice = catalog.resolve(key)
    if choice is None:
        await cb.message.edit_text(texts.MODEL_GONE)
        return
    topic.model_key, topic.reasoning_effort = choice.key, effort
    await topic.asave(update_fields=["model_key", "reasoning_effort"])
    done = texts.MODEL_SET.format(model=choice.label, effort=texts.EFFORT_LABELS[effort])
    items = runner.take_failed(topic.id) if flag == ["r"] else []
    if items:
        done += texts.MODEL_RETRY
    await cb.message.edit_text(done, parse_mode="HTML")
    if items:
        await runner.run_items(topic, items)
