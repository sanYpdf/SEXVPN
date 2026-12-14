from dataclasses import dataclass


MAX_TRANSACTION_AMOUNT = 10_000


@dataclass(frozen=True)
class Plan:
    code: str
    title: str
    days: int
    price: int  # integer minor currency units; RUB whole units for this starter


PLANS = (
    Plan("30d", "30 дней", 30, 139),
    Plan("180d", "180 дней", 180, 649),
    Plan("365d", "365 дней", 365, 1099),
)


def get_plan(code: str) -> Plan | None:
    return next((plan for plan in PLANS if plan.code == code), None)
