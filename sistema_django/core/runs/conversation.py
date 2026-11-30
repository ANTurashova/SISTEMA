"""Окно сообщений и сводка одной темы; Telegram остаётся архивом."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from core.tokens import estimate_tokens

from .models import SessionMessage, TopicSession

KEEP_RECENT = 4
COMPACT_BACKOFF = 10
SUMMARY_MAX_CHARS = 10_500


@dataclass(frozen=True)
class TurnInput:
    message_id: int | None
    text: str
    sent_at: datetime
    forwarded_from: str = ""
    from_agent: str = ""
    author: str = ""


def split_for_compact(messages: list[SessionMessage], keep_tokens: int) -> tuple[list, list]:
    """(в сводку, оставить дословно). Оставляем свежие сообщения, пока их меньше keep_tokens
    (но не меньше KEEP_RECENT), и начинаем оставленное с сообщения собеседника: вопрос и ответ
    на него не разрываются."""
    cut, kept_tokens = len(messages), 0
    while cut > 0:
        size = estimate_tokens(messages[cut - 1].text)
        if len(messages) - cut >= KEEP_RECENT and kept_tokens + size > keep_tokens:
            break
        cut -= 1
        kept_tokens += size
    while 0 < cut < len(messages) and messages[cut].role != SessionMessage.Role.USER:
        cut += 1
    return messages[:cut], messages[cut:]


def recent(messages: list[SessionMessage], budget_tokens: int) -> list[SessionMessage]:
    """Окно переписки для запроса: с конца, пока не кончится бюджет токенов (хотя бы одно)."""
    kept: list[SessionMessage] = []
    for message in reversed(messages):
        if kept and budget_tokens <= 0:
            break
        kept.append(message)
        budget_tokens -= estimate_tokens(message.text)
    return kept[::-1]


async def active_session(topic_id: int) -> TopicSession:
    session, _ = await TopicSession.objects.aget_or_create(topic_id=topic_id, is_active=True)
    return session


@sync_to_async
@transaction.atomic
def reset(topic_id: int) -> None:
    active = TopicSession.objects.filter(topic_id=topic_id, is_active=True)
    SessionMessage.objects.filter(session__in=active).delete()
    active.update(is_active=False, summary="", summary_at=None)
    TopicSession.objects.create(topic_id=topic_id)


async def window(session: TopicSession) -> list[SessionMessage]:
    return [message async for message in session.messages.all()]


@sync_to_async
@transaction.atomic
def record(session: TopicSession, inputs: list[TurnInput],
           answer: str, answer_id: int) -> None:
    SessionMessage.objects.bulk_create([
        *(SessionMessage(session=session, role=SessionMessage.Role.USER, text=item.text,
                         telegram_message_id=item.message_id, sent_at=item.sent_at,
                         forwarded_from=item.forwarded_from, from_agent=item.from_agent,
                         author=item.author)
          for item in inputs),
        SessionMessage(session=session, role=SessionMessage.Role.ASSISTANT,
                       text=answer, telegram_message_id=answer_id, sent_at=timezone.now()),
    ])


@sync_to_async
@transaction.atomic
def save_summary(session: TopicSession, summary: str, messages: list[SessionMessage]) -> None:
    session.summary, session.summary_at = summary, timezone.now()
    session.compacted_messages += len(messages)
    session.compact_failed_window = None
    session.save(update_fields=["summary", "summary_at", "compacted_messages", "compact_failed_window"])
    session.messages.filter(pk__in=[message.pk for message in messages]).delete()
