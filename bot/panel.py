from datetime import datetime, timezone
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from .config import settings


class PanelError(RuntimeError):
    pass


class PanelNotConfigured(PanelError):
    pass


class PanelRecordNotFound(PanelError):
    pass


class ThreeXUIProvider:
    """Client provisioning for the 3x-ui v3 REST API using a scoped Bearer token."""

    def _configured(self):
        if not settings.panel_enabled:
            raise PanelNotConfigured("Интеграция с 3x-ui отключена (PANEL_ENABLED=false).")
        if not settings.panel_base_url or not settings.panel_api_token:
            raise PanelNotConfigured("Заполни PANEL_BASE_URL и PANEL_API_TOKEN в .env и перезапусти бота.")

    def _client(self):
        return httpx.AsyncClient(
            headers={"Authorization": f"Bearer {settings.panel_api_token}"},
            timeout=20.0,
        )

    @staticmethod
    def _url(path: str):
        return settings.panel_base_url.rstrip("/") + path

    @staticmethod
    def _unwrap(response: httpx.Response):
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("success") is not True:
            message = payload.get("msg", "Неизвестный ответ 3x-ui") if isinstance(payload, dict) else "Неожиданный ответ 3x-ui"
            normalized_message = str(message).lower()
            if "not found" in normalized_message or "no client" in normalized_message:
                raise PanelRecordNotFound(f"3x-ui: {message}")
            raise PanelError(f"3x-ui: {message}")
        return payload.get("obj")

    async def list_inbounds(self):
        self._configured()
        async with self._client() as client:
            response = await client.get(self._url("/panel/api/inbounds/options"))
            result = self._unwrap(response)
        return result if isinstance(result, list) else []

    async def provision(self, telegram_id: int, expires_at: datetime):
        self._configured()
        inbound_ids = settings.selected_panel_inbound_ids
        if not inbound_ids:
            raise PanelNotConfigured("Укажи PANEL_INBOUND_ID или PANEL_INBOUND_IDS в .env и перезапусти бота.")

        inbounds = await self.list_inbounds()
        by_id = {int(item.get("id", 0)): item for item in inbounds}
        missing = [inbound_id for inbound_id in inbound_ids if inbound_id not in by_id]
        if missing:
            raise PanelError(f"Inbound ID {', '.join(map(str, missing))} не найден. Проверь результат /inbounds.")
        email = f"tg-{telegram_id}-{uuid4().hex[:10]}"
        sub_id = str(uuid4())
        expiry_ms = int(expires_at.astimezone(timezone.utc).timestamp() * 1000)
        body = {
            "client": {
                "email": email,
                "enable": True,
                "expiryTime": expiry_ms,
                "totalGB": 0,
                "limitIp": 0,
                "subId": sub_id,
                "comment": f"telegram:{telegram_id}",
            },
            "inboundIds": inbound_ids,
        }

        async with self._client() as client:
            try:
                self._unwrap(await client.post(self._url("/panel/api/clients/add"), json=body))
                links = self._unwrap(await client.get(self._url(f"/panel/api/clients/subLinks/{quote(sub_id, safe='')}")))
                if not isinstance(links, list) or not links:
                    raise PanelError("3x-ui создала клиента, но список узлов пуст. Проверь выбранные inbound'ы.")

                defaults = self._unwrap(await client.post(self._url("/panel/api/setting/defaultSettings")))
                sub_uri = defaults.get("subURI", "") if isinstance(defaults, dict) else ""
                if not isinstance(sub_uri, str) or not sub_uri:
                    raise PanelError("В 3x-ui не настроена публичная Subscription URI. Настрой сервер подписок в Settings → Subscription.")
                if not sub_uri.endswith("/"):
                    sub_uri += "/"
                subscription_url = sub_uri + sub_id
                if not subscription_url.lower().startswith("https://"):
                    raise PanelError("Сервер подписок сейчас отдаёт HTTP. Настрой HTTPS в Settings → Subscription или через reverse proxy перед выдачей ссылки.")
            except Exception:
                # Avoid leaving a partial client in the panel after a failed create/link request.
                try:
                    await client.post(self._url(f"/panel/api/clients/del/{quote(email, safe='')}"))
                finally:
                    raise
        return {"client_id": email, "email": email, "sub_id": sub_id,
                "subscription_url": subscription_url, "node_count": len(links)}

    async def update_client(self, client_identifier: str, subscription_url: str, fields: dict):
        """Update a panel client, resolving legacy stored UUIDs through its subId."""
        self._configured()
        async with self._client() as client:
            email = client_identifier
            # Older bot builds stored the protocol UUID instead of the client's email.
            # A subscription URL carries the stable subId, which 3x-ui can resolve.
            path = urlsplit(subscription_url).path.rstrip("/")
            sub_id = path.rsplit("/", 1)[-1] if path else ""
            if sub_id:
                try:
                    result = self._unwrap(await client.get(
                        self._url(f"/panel/api/clients/get/subId/{quote(sub_id, safe='')}")))
                except PanelError:
                    if not client_identifier.startswith("tg-"):
                        raise
                else:
                    records = result if isinstance(result, list) else [result]
                    record = next((item for item in records if isinstance(item, dict)), None)
                    if record:
                        client_data = record.get("client") if isinstance(record.get("client"), dict) else record
                        email = str(client_data.get("email") or "")
                    if not email:
                        raise PanelError("Не удалось найти email клиента по Sub ID в 3x-ui.")
            response = await client.post(
                self._url(f"/panel/api/clients/update/{quote(email, safe='')}"),
                json=fields,
            )
            self._unwrap(response)
        return email

    async def set_expiry(self, client_identifier: str, subscription_url: str, expires_at: datetime):
        """Set client expiry and ensure the client is enabled."""
        expiry_ms = int(expires_at.astimezone(timezone.utc).timestamp() * 1000)
        return await self.update_client(client_identifier, subscription_url,
                                        {"enable": True, "expiryTime": expiry_ms})

    async def set_enabled(self, client_identifier: str, subscription_url: str, enabled: bool):
        return await self.update_client(client_identifier, subscription_url, {"enable": enabled})

    async def delete_client(self, client_identifier: str, subscription_url: str):
        """Permanently remove a panel client, resolving legacy IDs through its subscription URL."""
        self._configured()
        email = client_identifier
        path = urlsplit(subscription_url).path.rstrip("/")
        sub_id = path.rsplit("/", 1)[-1] if path else ""
        async with self._client() as client:
            if sub_id:
                result = self._unwrap(await client.get(
                    self._url(f"/panel/api/clients/get/subId/{quote(sub_id, safe='')}")))
                records = result if isinstance(result, list) else [result]
                record = next((item for item in records if isinstance(item, dict)), None)
                client_data = record.get("client") if record and isinstance(record.get("client"), dict) else record
                if client_data:
                    email = str(client_data.get("email") or "")
            if not email:
                raise PanelError("Не удалось определить клиента 3x-ui для удаления.")
            self._unwrap(await client.post(
                self._url(f"/panel/api/clients/del/{quote(email, safe='')}")))
        return email


provider = ThreeXUIProvider()
