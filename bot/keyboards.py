from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .config import settings


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")]
    ])


def support_menu():
    rows = []
    username = settings.support_username.strip().lstrip("@")
    if username:
        rows.append([InlineKeyboardButton(text="✉️ Написать", url=f"https://t.me/{username}")])
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def home_actions():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔐 Мой VPN", callback_data="connect")],
        [InlineKeyboardButton(text="🔥 Купить VPN", callback_data="plans")],
        [InlineKeyboardButton(text="🆘 Помощь", callback_data="support")],
        [InlineKeyboardButton(text="🎁 Рефералы", callback_data="referral")],
    ])


def plans_menu(plans):
    rows = [[InlineKeyboardButton(text=f"{plan.days} дн. · {plan.price} {settings.currency}",
                                  callback_data=f"buy:{plan.code}")] for plan in plans]
    rows.append([InlineKeyboardButton(text="⌂ Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def plan_payment_menu(payment_url: str, order_id: int, amount: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💳 Оплатить {amount} ₽", url=payment_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"payment_check:{order_id}")],
        [InlineKeyboardButton(text="↩️ Вернуться на главную", callback_data="home")],
    ])


def payment_unavailable_menu(amount: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💳 Оплатить {amount} ₽", callback_data="payment_unavailable")],
        [InlineKeyboardButton(text="↩️ Вернуться на главную", callback_data="home")],
    ])


def guide_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔐 Мой VPN", callback_data="connect")],
        [InlineKeyboardButton(text="🔥 Купить VPN", callback_data="plans")],
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])


def connection_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔐 Мой VPN", callback_data="connect")],
        [InlineKeyboardButton(text="📲 Инструкция по установке", callback_data="guide")],
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])


def my_vpn_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Продлить VPN", callback_data="plans")],
        [InlineKeyboardButton(text="📲 Инструкция по установке", callback_data="guide")],
        [InlineKeyboardButton(text="⌂ Меню", callback_data="home")],
    ])
