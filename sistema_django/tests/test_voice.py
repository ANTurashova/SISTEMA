from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.types import Update

from bot import handlers, texts
from bot.formatting import markdown_to_html, quote_markdown
from bot.media import TelegramMedia
from bot.runner import Runner
from core.spheres import services
from core.spheres.models import Sphere

from .conftest import OWNER_A
from .fakes import FakeAdapter

pytestmark = pytest.mark.django_db(transaction=True)


class FakeTranscriber:
    def __init__(self, result: str | Exception) -> None:
        self.result = result
        self.paths = []

    async def transcribe(self, path):
        self.paths.append(path)
        assert path.read_bytes() == b"OggS"
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def voice_update(mid: int, caption: str = "") -> Update:
    message = {
        "message_id": mid, "date": 1700000000, "chat": {"id": -100, "type": "supergroup"},
        "from": {"id": OWNER_A, "is_bot": False, "first_name": "A"},
        "voice": {"file_id": f"voice{mid}", "file_unique_id": f"v{mid}", "duration": 3,
                  "mime_type": "audio/ogg", "file_size": 4},
    }
    if caption:
        message["caption"] = caption
    return Update.model_validate({"update_id": mid, "message": message})


@pytest.fixture
async def setup(data_dir, settings_obj, sender, monkeypatch):
    await services.register_pending_chat(-100, "ALPHA")
    await services.set_chat_kind(-100, Sphere.Kind.SPHERE)
    runner = Runner(sender, FakeAdapter([]), settings_obj)
    monkeypatch.setattr(runner, "run_items", AsyncMock())

    async def download(self, attachment, target):
        target.write_bytes(b"OggS")
    monkeypatch.setattr(TelegramMedia, "download", download)

    async def feed(update, speech):
        dispatcher = handlers.build_dispatcher(settings_obj, runner, speech)
        async with Bot("123:TEST").context() as bot:
            await dispatcher.feed_update(bot, update)
    return runner, feed


async def test_voice_is_transcribed_shown_and_answered(setup, sender, data_dir):
    runner, feed = setup
    speech = FakeTranscriber("Сделай deploy завтра")
    await feed(voice_update(7, caption="срочно"), speech)
    assert [markdown_to_html(t) for t in sender.texts()] == ["<blockquote>Сделай deploy завтра</blockquote>"]
    (_, items), _ = runner.run_items.await_args
    assert items[0].text == texts.VOICE_FOR_AGENT.format(text="Сделай deploy завтра") + "\nсрочно"
    assert items[0].ids == [7] and items[0].attachment is None
    assert not speech.paths[0].exists()


async def test_long_transcript_is_split(setup, sender):
    _, feed = setup
    await feed(voice_update(8), FakeTranscriber("слово " * 1500))
    parts = [markdown_to_html(t) for t in sender.texts()]
    assert len(parts) == 3
    assert all(p.startswith("<blockquote>слово") and p.endswith("слово</blockquote>") for p in parts)
    assert all(len(p.removeprefix("<blockquote>").removesuffix("</blockquote>")) <= 4096 for p in parts)


def test_transcript_quote_keeps_markup_characters_as_is():
    text = "1. Купить *молоко* и __хлеб__ ||x|| <b>y</b> & #тег [a](http://b.c) `код` >!z \\"
    md = quote_markdown(text + "\nвторая строка")
    assert markdown_to_html(md) == ("<blockquote>1. Купить *молоко* и __хлеб__ ||x|| &lt;b&gt;y&lt;/b&gt; &amp; "
                                    "#тег [a](http://b.c) `код` &gt;!z \\\nвторая строка</blockquote>")


@pytest.mark.parametrize("speech, reply", [
    (None, texts.VOICE_UNSUPPORTED),
    (FakeTranscriber(""), texts.VOICE_EMPTY),
    (FakeTranscriber(RuntimeError("boom")), texts.VOICE_FAILED),
])
async def test_voice_not_passed_on(setup, sender, speech, reply):
    runner, feed = setup
    await feed(voice_update(9), speech)
    assert sender.texts() == [reply]
    runner.run_items.assert_not_awaited()
