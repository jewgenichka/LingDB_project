"""Async OAuth/chat-completions client for GigaChat."""

import asyncio
import time
import uuid

import aiohttp


class GigaChatError(RuntimeError):
    """OAuth or chat-completions API error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GigaChatClient:
    AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
    CHAT_URL = "https://api.giga.chat/v1/chat/completions"
    MAX_RETRIES = 2
    RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

    def __init__(self, auth_key: str, model: str = "GigaChat-2") -> None:
        self.auth_key = (auth_key or "").strip()
        self.model = model
        self._access_token = ""
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._chat_semaphore = asyncio.Semaphore(1)

    @staticmethod
    def _retry_delay(headers, attempt: int) -> float:
        try:
            retry_after = float(headers.get("Retry-After", ""))
            if retry_after >= 0:
                return min(retry_after, 8.0)
        except (TypeError, ValueError):
            pass
        return min(0.75 * (2 ** attempt), 4.0)

    async def _post_json(
        self,
        url: str,
        headers: dict[str, str],
        *,
        timeout,
        error_context: str,
        data=None,
        json_body=None,
    ) -> dict:
        for attempt in range(self.MAX_RETRIES + 1):
            retry_delay = None
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(
                        url, headers=headers, data=data, json=json_body
                    ) as response:
                        if response.status >= 400:
                            status_code = response.status
                            if (status_code in self.RETRYABLE_STATUS_CODES
                                    and attempt < self.MAX_RETRIES):
                                retry_delay = self._retry_delay(response.headers, attempt)
                            else:
                                raise GigaChatError(
                                    f"{error_context} returned HTTP {status_code}",
                                    status_code=status_code,
                                )
                        else:
                            try:
                                return await response.json(content_type=None)
                            except (aiohttp.ContentTypeError, ValueError) as exc:
                                raise GigaChatError(
                                    f"{error_context} returned invalid JSON"
                                ) from exc
            except GigaChatError:
                raise
            except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientSSLError):
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt >= self.MAX_RETRIES:
                    raise
                retry_delay = min(0.75 * (2 ** attempt), 4.0)

            if retry_delay is not None:
                await asyncio.sleep(retry_delay)

        raise GigaChatError(f"{error_context} failed after retries")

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
            payload = await self._post_json(
                self.AUTH_URL,
                headers,
                timeout=timeout,
                data={"scope": "GIGACHAT_API_PERS"},
                error_context="GigaChat OAuth",
            )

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
            payload = await self._post_json(
                self.CHAT_URL,
                headers,
                timeout=timeout,
                json_body=body,
                error_context="GigaChat chat completion",
            )

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise GigaChatError("GigaChat response has no message content") from exc
        if not isinstance(content, str):
            raise GigaChatError("GigaChat message content is not text")
        return content
