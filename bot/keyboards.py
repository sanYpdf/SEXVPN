from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .config import settings


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")]
    ])


def subscription_menu(active: bool):
    rows = []
    if active:
        rows.append([InlineKeyboardButton(text="🔗 Ссылка", callback_data="connect")])
        rows.append([InlineKeyboardButton(text="📲 Инструкция", callback_data="guide")])
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def support_menu():
    rows = []
    username = settings.support_username.strip().lstrip("@")
    if username:
        rows.append([InlineKeyboardButton(text="✉️ Написать", url=f"https://t.me/{username}")])
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def home_actions():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
         InlineKeyboardButton(text="⚡ VPN", callback_data="connect")],
        [InlineKeyboardButton(text="📄 Подписка", callback_data="subscription"),
         InlineKeyboardButton(text="🎁 Рефералы", callback_data="referral")],
        [InlineKeyboardButton(text="📦 Тарифы", callback_data="plans"),
         InlineKeyboardButton(text="📲 Инструкция", callback_data="guide")],
        [InlineKeyboardButton(text="🆘 Помощь", callback_data="support")],
    ])


def plans_menu(plans, balance: int):
    rows = [[InlineKeyboardButton(text=f"{plan.days} дн. · {plan.price} {settings.currency}",
                                  callback_data=f"buy:{plan.code}")] for plan in plans]
    rows.append([InlineKeyboardButton(text=f"💰 {balance} {settings.currency}", callback_data="profile")])
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_menu():
    rows = [[InlineKeyboardButton(text=f"{amount} {settings.currency}",
                                  callback_data=f"topup:{amount}")] for amount in (100, 300, 500, 1000)]
    rows.append([InlineKeyboardButton(text="👤 Профиль", callback_data="profile")])
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_payment_menu(payment_url: str, order_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Оплатить", url=payment_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"topup_check:{order_id}")],
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
         InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])


def profile_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Пополнить", callback_data="topup")],
        [InlineKeyboardButton(text="📦 Тарифы", callback_data="plans")],
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])


def connection_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
         InlineKeyboardButton(text="📦 Тарифы", callback_data="plans")],
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])
