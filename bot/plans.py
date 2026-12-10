from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    code: str
    title: str
    days: int
    price: int  # integer minor currency units; RUB whole units for this starter


# Edit these starter examples before opening the bot to customers.
PLANS = (
    Plan("30d", "30 дней", 30, 300),
    Plan("90d", "90 дней", 90, 800),
    Plan("365d", "365 дней", 365, 2500),
)


def get_plan(code: str) -> Plan | None:
    return next((plan for plan in PLANS if plan.code == code), None)
