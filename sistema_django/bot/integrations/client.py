"""Клиент бота к контейнеру integrations (gcal_service/server.py)."""
from __future__ import annotations

import os

import aiohttp

TOKEN_ENV = "INTEGRATIONS_TOKEN"
TIMEOUT = aiohttp.ClientTimeout(total=40)


class IntegrationError(Exception):
    """Сервис ответил ошибкой или недоступен: текст можно показать пользователю и модели."""


class IntegrationsClient:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    @classmethod
    def from_env(cls, url: str) -> "IntegrationsClient | None":
        token = os.environ.get(TOKEN_ENV, "")
        return cls(url, token) if token else None

    async def calendar(self, action: str, **body):
        return await self._call(f"calendar/{action}", "календаря", body)

    async def tracker(self, action: str, **body):
        return await self._call(f"tracker/{action}", "Яндекс Трекера", body)

    async def _call(self, path: str, label: str, body: dict):
        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
                async with session.post(f"{self.url}/v1/{path}", json=body,
                                        headers={"Authorization": f"Bearer {self.token}"}) as resp:
                    data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise IntegrationError(f"сервис {label} недоступен ({type(exc).__name__})") from None
        if not isinstance(data, dict) or not data.get("ok"):
            error = data.get("error") if isinstance(data, dict) else None
            raise IntegrationError(error or f"сервис {label} ответил ошибкой")
        return data.get("data")
