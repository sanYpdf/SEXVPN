from decimal import Decimal, InvalidOperation

import httpx

from .config import settings


class YooKassaError(RuntimeError):
    pass


class YooKassaProvider:
    base_url = "https://api.yookassa.ru/v3"

    @property
    def configured(self) -> bool:
        return bool(settings.yookassa_shop_id.strip() and settings.yookassa_secret_key.strip())

    def _client(self):
        if not self.configured:
            raise YooKassaError("ЮKassa не настроена: укажи YOOKASSA_SHOP_ID и YOOKASSA_SECRET_KEY в .env.")
        return httpx.AsyncClient(
            auth=(settings.yookassa_shop_id.strip(), settings.yookassa_secret_key.strip()),
            timeout=25,
        )

    @staticmethod
    def _parse(response: httpx.Response) -> dict:
        try:
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise YooKassaError("Не удалось связаться с API ЮKassa.") from exc
        if not isinstance(payload, dict):
            raise YooKassaError("ЮKassa вернула неожиданный ответ.")
        return payload

    async def create_payment(self, *, amount: int, order_id: int, telegram_id: int,
                             return_url: str, idempotence_key: str) -> dict:
        body = {
            "amount": {"value": f"{amount:.2f}", "currency": "RUB"},
            "capture": True,
            "confirmation": {"type": "redirect", "return_url": return_url},
            "description": f"Пополнение баланса SEXVPN, заявка {order_id}",
            "metadata": {"topup_id": str(order_id), "telegram_id": str(telegram_id)},
        }
        async with self._client() as client:
            payload = self._parse(await client.post(
                f"{self.base_url}/payments", json=body,
                headers={"Idempotence-Key": idempotence_key}))
        confirmation = payload.get("confirmation") or {}
        payment_url = confirmation.get("confirmation_url") if isinstance(confirmation, dict) else None
        payment_id = payload.get("id")
        if not payment_id or not payment_url:
            raise YooKassaError("ЮKassa не вернула ссылку для оплаты.")
        return {"id": str(payment_id), "url": payment_url, "status": payload.get("status", "pending")}

    async def get_payment(self, payment_id: str) -> dict:
        async with self._client() as client:
            return self._parse(await client.get(f"{self.base_url}/payments/{payment_id}"))

    @staticmethod
    def paid_amount(payment: dict) -> int | None:
        amount = payment.get("amount") or {}
        if amount.get("currency") != "RUB":
            return None
        try:
            value = Decimal(str(amount.get("value", "")))
        except InvalidOperation:
            return None
        if value != value.to_integral_value():
            return None
        return int(value)


yookassa = YooKassaProvider()
