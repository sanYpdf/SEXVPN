from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import httpx

from .config import settings


class PlategaError(RuntimeError):
    pass


class PlategaProvider:
    @property
    def configured(self) -> bool:
        return bool(settings.platega_merchant_id.strip() and settings.platega_secret.strip())

    def _client(self):
        if not self.configured:
            raise PlategaError("Platega не настроена: добавьте Merchant ID и API Secret в .env.")
        return httpx.AsyncClient(
            base_url=settings.platega_base_url.rstrip("/"),
            headers={
                "X-MerchantId": settings.platega_merchant_id.strip(),
                "X-Secret": settings.platega_secret.strip(),
                "Content-Type": "application/json",
            },
            timeout=25,
        )

    @staticmethod
    def _payload(response: httpx.Response) -> dict:
        try:
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PlategaError("Не удалось связаться с платёжной кассой.") from exc
        if not isinstance(payload, dict):
            raise PlategaError("Касса вернула неожиданный ответ.")
        return payload

    async def create_plan_payment(self, *, amount: int, order_id: int, plan_title: str,
                                  telegram_id: int, payer_identifier: str, return_url: str) -> dict:
        body = {
            "paymentDetails": {"amount": amount, "currency": "RUB"},
            "description": f"SEXVPN — {plan_title}, заказ {order_id}",
            "return": return_url,
            "failedUrl": return_url,
            "payload": f"sexvpn-plan-order:{order_id}",
            "metadata": {
                "userId": str(telegram_id),
                "user_email": payer_identifier,
            },
        }
        async with self._client() as client:
            payload = self._payload(await client.post("/v2/transaction/process", json=body))
        transaction_id = payload.get("transactionId")
        payment_url = payload.get("redirect") or payload.get("url")
        if not transaction_id or not isinstance(payment_url, str) or not payment_url.startswith("https://"):
            raise PlategaError("Касса не вернула корректный ID и HTTPS-ссылку на оплату.")
        return {"id": str(transaction_id), "url": payment_url, "status": str(payload.get("status", "PENDING"))}

    async def get_transaction(self, transaction_id: str) -> dict:
        async with self._client() as client:
            return self._payload(await client.get(f"/transaction/{quote(transaction_id, safe='')}"))

    @staticmethod
    def confirmed_amount(transaction: dict) -> int | None:
        details = transaction.get("paymentDetails")
        if not isinstance(details, dict) or details.get("currency") != "RUB":
            return None
        try:
            amount = Decimal(str(details.get("amount", "")))
        except InvalidOperation:
            return None
        if amount != amount.to_integral_value():
            return None
        return int(amount)


platega = PlategaProvider()
