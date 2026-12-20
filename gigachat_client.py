"""Async OAuth/chat-completions client for GigaChat."""

import asyncio
import time
import uuid

import aiohttp


class GigaChatError(RuntimeError):
    """OAuth or chat-completions API error."""


class GigaChatClient:
    AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
    CHAT_URL = "https://api.giga.chat/v1/chat/completions"

    def __init__(self, auth_key: str, model: str = "GigaChat-2") -> None:
        self.auth_key = (auth_key or "").strip()
        self.model = model
        self._access_token = ""
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._chat_semaphore = asyncio.Semaphore(1)

    async def _get_access_token(self) -> str:
        if not self.auth_key:
            raise GigaChatError("GIGACHAT_AUTH_KEY is not configured")
        if self._access_token and time.monotonic() < self._token_expires_at - 60:
            return self._access_token

        async with self._token_lock:
            if self._access_token and time.monotonic() < self._token_expires_at - 60:
                return self._access_token
            headers = {
                "Authorization": f"Basic {self.auth_key}",
                "RqUID": str(uuid.uuid4()),
                "Content-Type": "application/x-www-form-urlencoded",
            }
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    self.AUTH_URL,
                    headers=headers,
                    data={"scope": "GIGACHAT_API_PERS"},
                ) as response:
                    if response.status >= 400:
                        raise GigaChatError(
                            f"GigaChat OAuth returned HTTP {response.status}"
                        )
                    try:
                        payload = await response.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError) as exc:
                        raise GigaChatError("GigaChat OAuth returned invalid JSON") from exc

            token = payload.get("access_token") if isinstance(payload, dict) else None
            if not isinstance(token, str) or not token:
                raise GigaChatError("GigaChat OAuth response has no access token")
            try:
                expires_at = float(payload.get("expires_at", 0))
                ttl = expires_at / 1000 - time.time() if expires_at else 1800
            except (TypeError, ValueError):
                ttl = 1800
            self._access_token = token
            self._token_expires_at = time.monotonic() + max(0, ttl)
            return token

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> str:
        token = await self._get_access_token()
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=60)

        async with self._chat_semaphore:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.CHAT_URL, headers=headers, json=body) as response:
                    if response.status >= 400:
                        raise GigaChatError(
                            f"GigaChat chat completion returned HTTP {response.status}"
                        )
                    try:
                        payload = await response.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError) as exc:
                        raise GigaChatError("GigaChat returned invalid JSON") from exc

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise GigaChatError("GigaChat response has no message content") from exc
        if not isinstance(content, str):
            raise GigaChatError("GigaChat message content is not text")
        return content
