from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from .config import settings


def bottom_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⚡ Подключить"), KeyboardButton(text="👤 Подписка")],
            [KeyboardButton(text="🎁 Пригласить"), KeyboardButton(text="📦 Тарифы")],
            [KeyboardButton(text="📲 Инструкция"), KeyboardButton(text="🆘 Помощь")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выбери действие",
    )


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="home")]
    ])


def subscription_menu(active: bool):
    rows = []
    if active:
        rows.append([InlineKeyboardButton(text="🔗 Получить ссылку", callback_data="connect")])
        rows.append([InlineKeyboardButton(text="📲 Как подключить", callback_data="guide")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def support_menu():
    rows = []
    username = settings.support_username.strip().lstrip("@")
    if username:
        rows.append([InlineKeyboardButton(text="Написать в поддержку", url=f"https://t.me/{username}")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def home_actions():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Профиль и баланс", callback_data="profile")],
        [InlineKeyboardButton(text="⚡ Подключить VPN", callback_data="connect"),
         InlineKeyboardButton(text="👤 Подписка", callback_data="subscription")],
        [InlineKeyboardButton(text="🎁 Пригласить друга", callback_data="referral"),
         InlineKeyboardButton(text="📦 Тарифы", callback_data="plans")],
        [InlineKeyboardButton(text="📲 Инструкция", callback_data="guide"),
         InlineKeyboardButton(text="🆘 Помощь", callback_data="support")],
    ])


def plans_menu(plans, balance: int):
    rows = [[InlineKeyboardButton(text=f"{plan.title} — {plan.price} {settings.currency}",
                                  callback_data=f"buy:{plan.code}")] for plan in plans]
    rows.append([InlineKeyboardButton(text=f"💰 Баланс: {balance} {settings.currency}", callback_data="profile")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_menu():
    rows = [[InlineKeyboardButton(text=f"Пополнить на {amount} {settings.currency}",
                                  callback_data=f"topup:{amount}")] for amount in (100, 300, 500, 1000)]
    rows.append([InlineKeyboardButton(text="⬅️ В профиль", callback_data="profile")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Пополнить баланс", callback_data="topup")],
        [InlineKeyboardButton(text="📦 Выбрать тариф", callback_data="plans")],
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="home")],
    ])
