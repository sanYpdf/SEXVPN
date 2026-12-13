import asyncio
import html
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, Message, FSInputFile, ReplyKeyboardRemove

from .config import settings
from .db import Database
from .keyboards import back_menu, home_actions, subscription_menu, support_menu, plans_menu, topup_menu, profile_menu, connection_menu, topup_payment_menu
from .panel import PanelError, PanelNotConfigured, PanelRecordNotFound, provider
from .payments import YooKassaError, yookassa
from .plans import PLANS, get_plan

logging.basicConfig(level=logging.INFO)
db = Database(settings.database_path)
dp = Dispatcher()
try:
    MOSCOW = ZoneInfo("Europe/Moscow")
except ZoneInfoNotFoundError:  # Windows Python may not include IANA timezone data.
    MOSCOW = timezone(timedelta(hours=3))


def subscription_active(sub) -> bool:
    return bool(sub and sub["status"] == "active"
                and datetime.fromisoformat(sub["expires_at"]) > datetime.now(timezone.utc))


def format_expiry(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(MOSCOW).strftime("%d.%m.%Y, %H:%M МСК")


async def edit_callback_screen(callback: CallbackQuery, text: str, *, reply_markup=None,
                               parse_mode: str | None = None):
    """Edit either a text message or the caption of a photo menu message."""
    await delete_previous_screen(callback.bot, callback.message.chat.id,
                                 callback.from_user.id, callback.message.message_id)
    if callback.message.photo:
        sent = await callback.message.edit_caption(
            caption=text, reply_markup=reply_markup, parse_mode=parse_mode)
    else:
        sent = await callback.message.edit_text(
            text, reply_markup=reply_markup, parse_mode=parse_mode)
    await db.set_last_message_id(callback.from_user.id, callback.message.message_id)
    return sent


async def delete_previous_screen(bot: Bot, chat_id: int, telegram_id: int,
                                 keep_message_id: int | None = None):
    previous_id = await db.last_message_id(telegram_id)
    if previous_id and previous_id != keep_message_id:
        try:
            await bot.delete_message(chat_id, previous_id)
        except TelegramAPIError:
            logging.debug("Previous bot screen %s was already unavailable", previous_id)


async def send_screen(message: Message, text: str, *, reply_markup=None,
                      parse_mode: str | None = None):
    await delete_previous_screen(message.bot, message.chat.id, message.from_user.id)
    sent = await message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
    await db.set_last_message_id(message.from_user.id, sent.message_id)
    return sent


def home_text(first_name: str = "") -> str:
    greeting = f"Привет, {html.escape(first_name)}! 👋\n\n" if first_name else ""
    return (
        f"{greeting}<b>⚡️ SEXVPN</b>\n"
        "Быстрый доступ к VPN — в одном месте.\n\n"
        "🎁 <b>Новым пользователям — 3 дня в подарок</b>\n"
        "💌 Приглашай друзей и получай бонус на баланс за каждого.\n\n"
        "Выбери нужный раздел кнопками ниже."
    )


@dp.message(CommandStart())
async def start(message: Message):
    payload = (message.text or "").split(maxsplit=1)
    referrer_id = None
    if len(payload) > 1 and payload[1].startswith("ref_") and payload[1][4:].isdigit():
        referrer_id = int(payload[1][4:])
    is_new = await db.upsert_user(message.from_user, referrer_id)
    await delete_previous_screen(message.bot, message.chat.id, message.from_user.id)
    trial_message = ""
    if is_new:
        await db.ensure_trial_record(message.from_user.id)
    if await db.initial_trial_pending(message.from_user.id):
        try:
            now = datetime.now(timezone.utc)
            credentials = await provider.provision(message.from_user.id, now + timedelta(days=3))
            expiry = await db.add_trial_subscription(message.from_user.id, "trial-3d", 3,
                                                      credentials["client_id"], credentials["subscription_url"],
                                                      await db.initial_trial_created_at(message.from_user.id))
            await db.mark_initial_trial_granted(message.from_user.id)
            trial_message = (f"\n\n✅ Твои <b>3 бесплатных дня</b> активированы до {format_expiry(expiry.isoformat())}."
                             "\nОткрой «⚡ Подключить», чтобы получить ссылку.")
        except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
            logging.exception("Could not provision initial trial for %s", message.from_user.id)
            trial_message = "\n\n🎁 Три бесплатных дня уже ждут тебя. Для их активации администратору нужно настроить VPN-сервер."

    if await db.reward_referral(message.from_user.id, 300):
        referrer_id = await db.referral_reward_referrer(message.from_user.id)
        if referrer_id:
            try:
                await message.bot.send_message(referrer_id,
                    "🎉 Друг присоединился по твоей ссылке! На баланс начислено 300 RUB.",
                    reply_markup=profile_menu())
            except Exception:
                logging.info("Could not notify referrer %s", referrer_id)
    caption = home_text(message.from_user.first_name or "") + trial_message
    banner = Path(settings.banner_image_path)
    if banner.is_file():
        sent = await message.answer_photo(FSInputFile(banner), caption=caption, parse_mode="HTML",
                                          reply_markup=home_actions())
    else:
        sent = await message.answer(caption, parse_mode="HTML", reply_markup=home_actions())
    await db.set_last_message_id(message.from_user.id, sent.message_id)
    # Remove reply keyboards left by older bot versions without leaving a cleanup message in chat.
    cleanup = await message.answer("Клавиатура скрыта.", reply_markup=ReplyKeyboardRemove())
    try:
        await cleanup.delete()
    except TelegramAPIError:
        pass


@dp.message(Command("help"))
async def help_cmd(message: Message):
    text = (
        "🧭 Помощь SEXVPN\n\n"
        "Чтобы подключиться, открой «Моя подписка» и получи персональную ссылку. "
        "Затем добавь её в своё VPN-приложение как подписку и обнови список серверов.\n\n"
        "Если не подключается: обнови подписку, выбери другой сервер и перезапусти приложение.\n\n"
        "Команды: /start, /help"
    )
    if message.from_user.id in settings.admins:
        text += "\n\nАдминистратор: /inbounds, /issue <telegram_id> <дней>, /revoke <telegram_id>, /addbalance <telegram_id> <сумма>, /stats"
    await send_screen(message, text, reply_markup=home_actions())


@dp.message(F.text.in_({"⚡ Подключить VPN", "⚡ Подключить"}))
async def menu_connect(message: Message):
    sub = await db.latest_subscription(message.from_user.id)
    if not sub or not subscription_active(sub) or not sub["connection_uri"]:
        return await send_screen(message,
            "🔐 Подписка пока не активна. Выбери тариф и оплати его с баланса.",
            reply_markup=home_actions())
    link = html.escape(sub["connection_uri"])
    await send_screen(message,
        "🔗 <b>Твоя персональная ссылка подписки</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Скопируй ссылку и добавь её в VPN-приложение через «Добавить подписку». "
        "Не пересылай её другим — она даёт доступ к твоим серверам.",
        parse_mode="HTML", reply_markup=home_actions())


@dp.message(F.text.in_({"👤 Моя подписка", "👤 Подписка"}))
async def menu_subscription(message: Message):
    sub = await db.latest_subscription(message.from_user.id)
    if not sub:
        text = "👤 Моя подписка\n\nПока нет активной подписки."
    else:
        active = subscription_active(sub)
        status = "✅ Активна" if active else "⌛ Истекла"
        text = f"👤 Моя подписка\n\n{status}\nДействует до: {format_expiry(sub['expires_at'])}"
    await send_screen(message, text, reply_markup=home_actions())


@dp.message(F.text == "📦 Тарифы")
async def menu_plans(message: Message):
    user = await db.get_user(message.from_user.id)
    periods = "\n".join(f"• {plan.title} — {plan.price} {settings.currency}" for plan in PLANS)
    await send_screen(message,
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nВыбери тариф для покупки с баланса.",
        reply_markup=plans_menu(PLANS, user["balance"] if user else 0))


@dp.message(F.text.in_({"📲 Как подключить", "📲 Инструкция"}))
async def menu_guide(message: Message):
    await send_screen(message,
        "📲 Как подключить VPN\n\n"
        "1. Открой «Моя подписка» и получи персональную ссылку.\n"
        "2. В VPN-приложении нажми «+» или «Добавить подписку».\n"
        "3. Вставь ссылку, сохрани её и обнови список серверов.\n"
        "4. Выбери сервер и подключись.\n\n"
        "Если серверы не появились, обнови подписку ещё раз.",
        reply_markup=home_actions())


@dp.message(F.text == "🆘 Помощь")
async def menu_support(message: Message):
    if settings.support_username.strip():
        text = "🆘 Поддержка\n\nОпиши устройство, VPN-приложение и текст ошибки — так мы быстрее разберёмся."
    else:
        text = "🆘 Помощь\n\nСначала попробуй обновить подписку, выбрать другой сервер и перезапустить приложение.\n\nКонтакт поддержки пока не настроен."
    await send_screen(message, text, reply_markup=support_menu())


@dp.message(F.text == "🎁 Пригласить")
async def menu_referral(message: Message):
    await send_referral(message.bot, message.chat.id, message.from_user.id, reply_markup=back_menu())


async def send_referral(bot: Bot, chat_id: int, telegram_id: int, reply_markup=None):
    me = await bot.get_me()
    count = await db.referral_stats(telegram_id)
    text = ("🎁 <b>Пригласи друга — получи 300 RUB на баланс</b>\n\n"
            "Поделись ссылкой ниже. Когда новый пользователь впервые запустит бота, "
            "тебе автоматически начислят бонус, который можно потратить на тариф.\n\n"
            f"👥 Приглашено друзей: <b>{count}</b>\n"
            f"🔗 <code>https://t.me/{me.username}?start=ref_{telegram_id}</code>")
    await delete_previous_screen(bot, chat_id, telegram_id)
    sent = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=reply_markup)
    await db.set_last_message_id(telegram_id, sent.message_id)
    return sent


@dp.message(Command("myid"))
async def my_id(message: Message):
    await message.answer(f"Твой Telegram ID: {message.from_user.id}")


@dp.message(Command("addbalance"))
async def add_balance(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    args = (message.text or "").split()
    if len(args) != 3 or not args[1].isdigit() or not args[2].isdigit() or int(args[2]) <= 0:
        return await message.answer("Формат: /addbalance <telegram_id> <сумма>")
    try:
        balance = await db.add_balance(int(args[1]), int(args[2]), f"admin:{message.from_user.id}")
    except ValueError as exc:
        return await message.answer(str(exc))
    await message.answer(f"Баланс пользователя {args[1]}: {balance} {settings.currency}")


@dp.message(Command("stats"))
async def stats(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    users, active = await db.stats()
    await message.answer(f"Пользователей: {users}\nАктивных подписок: {active}")


@dp.message(Command("revoke"))
async def revoke_subscription(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    args = (message.text or "").split()
    if len(args) != 2 or not args[1].isdigit():
        return await message.answer("Формат: /revoke <telegram_id>")

    telegram_id = int(args[1])
    sub = await db.latest_subscription(telegram_id)
    if not sub:
        return await message.answer("У пользователя нет подписки.")
    if sub["status"] == "revoked":
        return await message.answer("Подписка уже отключена.")

    panel_missing = False
    if sub["panel_client_id"] and sub["connection_uri"]:
        try:
            await provider.set_enabled(sub["panel_client_id"], sub["connection_uri"], False)
        except PanelRecordNotFound:
            panel_missing = True
        except (PanelError, httpx.HTTPError) as exc:
            logging.exception("Could not disable 3x-ui client for Telegram user %s", telegram_id)
            return await message.answer(f"Не удалось отключить клиента в 3x-ui: {exc}")

    changed = await db.revoke_latest_subscription(telegram_id)
    if not changed:
        return await message.answer("Не удалось обновить запись подписки.")

    suffix = " Клиент уже отсутствовал в 3x-ui." if panel_missing else ""
    await message.answer(f"Подписка пользователя {telegram_id} отключена.{suffix}")
    try:
        await message.bot.send_message(telegram_id, "Твоя VPN-подписка отключена администратором.")
    except Exception:
        logging.info("Could not notify revoked user %s", telegram_id)


@dp.message(Command("inbounds"))
async def inbounds(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    try:
        rows = await provider.list_inbounds()
    except (PanelError, httpx.HTTPError) as exc:
        return await message.answer(f"Не удалось получить список из 3x-ui: {exc}")
    if not rows:
        return await message.answer("3x-ui не вернула inbound-подключения.")
    lines = ["Подключения в 3x-ui (ID — протокол — название):"]
    lines.extend(f"{item.get('id')} — {item.get('protocol', '?')} — {item.get('remark') or item.get('tag') or '(без названия)'}"
                 for item in rows)
    await message.answer("\n".join(lines))


@dp.message(Command("issue"))
async def issue(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    args = (message.text or "").split()
    if len(args) != 3 or not args[1].isdigit() or not args[2].isdigit() or not 1 <= int(args[2]) <= 3650:
        return await message.answer("Формат: /issue <telegram_id> <дней>. Например: /issue 123456789 30")
    telegram_id, days = int(args[1]), int(args[2])
    user = await db.get_user(telegram_id)
    if not user:
        return await message.answer("Пользователь должен сначала открыть бота и нажать Start.")
    starts_at = datetime.now(timezone.utc)
    expires_at = starts_at + timedelta(days=days)
    try:
        previous = await db.latest_subscription(telegram_id)
        if previous and previous["panel_client_id"] and previous["connection_uri"]:
            try:
                panel_email = await provider.set_expiry(
                    previous["panel_client_id"], previous["connection_uri"], expires_at)
                credentials = {
                    "client_id": panel_email,
                    "subscription_url": previous["connection_uri"],
                    "node_count": len(settings.selected_panel_inbound_ids),
                }
            except PanelRecordNotFound:
                logging.warning("Stored panel client not found; creating replacement for Telegram user %s", telegram_id)
                credentials = await provider.provision(telegram_id, expires_at)
        else:
            credentials = await provider.provision(telegram_id, expires_at)
        await db.record_subscription(telegram_id, f"manual-{days}d", starts_at, expires_at,
                                     credentials["client_id"], credentials["subscription_url"])
    except (PanelError, httpx.HTTPError, ValueError) as exc:
        logging.exception("Manual VPN provisioning failed for telegram user %s", telegram_id)
        return await message.answer(f"Не удалось выдать подписку: {exc}")

    expiry_text = expires_at.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    try:
        await message.bot.send_message(telegram_id,
            f"🔐 Тестовая VPN-подписка активирована до {expiry_text}.\n\n"
            f"В подписке узлов: {credentials['node_count']}\n"
            "Добавь ссылку подписки в VPN-приложение (считай её паролем):\n" + credentials["subscription_url"],
            reply_markup=connection_menu())
    except Exception:
        logging.exception("Provisioned VPN but could not message telegram user %s", telegram_id)
        return await message.answer(f"Подписка создана в 3x-ui, но бот не смог написать пользователю.\n"
                                    f"Отправь ссылку подписки ему безопасно:\n{credentials['subscription_url']}")
    await message.answer(f"Выдана индивидуальная подписка Telegram ID {telegram_id}: {credentials['node_count']} узлов, до {expiry_text}.")


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery):
    banner = Path(settings.banner_image_path)
    await delete_previous_screen(callback.bot, callback.message.chat.id,
                                 callback.from_user.id, callback.message.message_id)
    if banner.is_file():
        if callback.message.photo:
            await edit_callback_screen(callback, home_text(), parse_mode="HTML",
                                       reply_markup=home_actions())
        else:
            try:
                await callback.message.delete()
            except TelegramAPIError:
                pass
            sent = await callback.message.answer_photo(FSInputFile(banner), caption=home_text(),
                                                       parse_mode="HTML", reply_markup=home_actions())
            await db.set_last_message_id(callback.from_user.id, sent.message_id)
    else:
        await edit_callback_screen(callback, home_text(), parse_mode="HTML",
                                   reply_markup=home_actions())
    await callback.answer()


@dp.callback_query(F.data == "connect")
async def connect(callback: CallbackQuery):
    sub = await db.latest_subscription(callback.from_user.id)
    if not sub or not subscription_active(sub) or not sub["connection_uri"]:
        await edit_callback_screen(callback,
            "🔐 Подписка пока не активна.\n\n"
            "Выбери тариф и оплати его с баланса.",
            reply_markup=connection_menu())
        return await callback.answer()
    link = html.escape(sub["connection_uri"])
    await edit_callback_screen(callback,
        "🔗 <b>Твоя персональная ссылка подписки</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Скопируй ссылку и добавь её в VPN-приложение через «Добавить подписку». "
        "Не пересылай её другим — она даёт доступ к твоим серверам.",
        parse_mode="HTML", reply_markup=connection_menu())
    await callback.answer()


@dp.callback_query(F.data == "guide")
async def guide(callback: CallbackQuery):
    await edit_callback_screen(callback,
        "📲 Как подключить VPN\n\n"
        "1. Открой «Моя подписка» и получи персональную ссылку.\n"
        "2. В VPN-приложении нажми «+» или «Добавить подписку».\n"
        "3. Вставь ссылку, сохрани её и обнови список серверов.\n"
        "4. Выбери сервер и подключись.\n\n"
        "Если серверы не появились, обнови подписку ещё раз.", reply_markup=back_menu())
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    if settings.support_username.strip():
        text = "🆘 Поддержка\n\nОпиши устройство, VPN-приложение и текст ошибки — так мы быстрее разберёмся."
    else:
        text = "🆘 Помощь\n\nСначала попробуй обновить подписку, выбрать другой сервер и перезапустить приложение.\n\nКонтакт поддержки пока не настроен."
    await edit_callback_screen(callback, text, reply_markup=support_menu())
    await callback.answer()


@dp.callback_query(F.data == "balance")
async def balance(callback: CallbackQuery):
    user = await db.get_user(callback.from_user.id)
    await edit_callback_screen(callback, f"Баланс: {user['balance'] if user else 0} {settings.currency}", reply_markup=profile_menu())
    await callback.answer()


@dp.callback_query(F.data == "profile")
async def profile(callback: CallbackQuery):
    user = await db.get_user(callback.from_user.id)
    sub = await db.latest_subscription(callback.from_user.id)
    active = subscription_active(sub)
    status = (f"✅ Активна до {format_expiry(sub['expires_at'])}" if active else "Нет активной подписки")
    text = (f"👤 Профиль\n\nИмя: {html.escape(callback.from_user.full_name or '')}\n"
            f"Telegram ID: <code>{callback.from_user.id}</code>\n"
            f"Баланс: <b>{user['balance'] if user else 0} {settings.currency}</b>\n"
            f"Подписка: {status}")
    await edit_callback_screen(callback, text, parse_mode="HTML", reply_markup=profile_menu())
    await callback.answer()


@dp.callback_query(F.data == "plans")
async def plans(callback: CallbackQuery):
    user = await db.get_user(callback.from_user.id)
    periods = "\n".join(f"• {plan.title} — {plan.price} {settings.currency}" for plan in PLANS)
    await edit_callback_screen(callback,
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nВыбери тариф для покупки с баланса.",
        reply_markup=plans_menu(PLANS, user["balance"] if user else 0))
    await callback.answer()


@dp.callback_query(F.data == "referral")
async def referral(callback: CallbackQuery):
    me = await callback.bot.get_me()
    count = await db.referral_stats(callback.from_user.id)
    text = ("🎁 <b>Пригласи друга — получи 300 RUB на баланс</b>\n\n"
            "Поделись ссылкой ниже. Когда новый пользователь впервые запустит бота, "
            "тебе автоматически начислят бонус, который можно потратить на тариф.\n\n"
            f"👥 Приглашено друзей: <b>{count}</b>\n"
            f"🔗 <code>https://t.me/{me.username}?start=ref_{callback.from_user.id}</code>")
    await edit_callback_screen(callback, text, parse_mode="HTML", reply_markup=back_menu())
    await callback.answer()


@dp.callback_query(F.data == "topup")
async def topup(callback: CallbackQuery):
    await edit_callback_screen(callback,
        "💳 Пополнение баланса через ЮKassa\n\nВыбери сумму пополнения:",
        reply_markup=topup_menu())
    await callback.answer()


@dp.callback_query(F.data.startswith("topup:"))
async def create_topup(callback: CallbackQuery):
    try:
        amount = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return await callback.answer("Сумма пополнения некорректна", show_alert=True)
    if amount not in {100, 300, 500, 1000}:
        return await callback.answer("Сумма пополнения недоступна", show_alert=True)
    if not yookassa.configured:
        return await callback.answer("ЮKassa ещё не настроена: добавь Shop ID и секретный ключ в .env.", show_alert=True)
    order_id, idempotence_key = await db.create_topup(callback.from_user.id, amount)
    try:
        bot_user = await callback.bot.get_me()
        payment = await yookassa.create_payment(
            amount=amount, order_id=order_id, telegram_id=callback.from_user.id,
            return_url=f"https://t.me/{bot_user.username}", idempotence_key=idempotence_key)
        await db.save_topup_payment(order_id, payment["id"], payment["url"])
    except YooKassaError:
        logging.exception("YooKassa payment creation failed for topup %s", order_id)
        await callback.answer("Не удалось создать платёж. Попробуй позже.", show_alert=True)
        return
    await edit_callback_screen(callback,
        f"💳 Пополнение на {amount} {settings.currency}\n\n"
        "После оплаты нажми «Проверить оплату». Баланс зачислится только после подтверждения ЮKassa.",
        reply_markup=topup_payment_menu(payment["url"], order_id))
    await callback.answer()


@dp.callback_query(F.data.startswith("topup_check:"))
async def check_topup(callback: CallbackQuery):
    try:
        order_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return await callback.answer("Заявка на оплату не найдена.", show_alert=True)
    topup = await db.get_topup(order_id, callback.from_user.id)
    if not topup or not topup["payment_id"]:
        return await callback.answer("Платёж не найден.", show_alert=True)
    if topup["status"] == "succeeded":
        return await callback.answer("Этот платёж уже зачислен.", show_alert=True)
    if not yookassa.configured:
        return await callback.answer("ЮKassa не настроена.", show_alert=True)
    try:
        payment = await yookassa.get_payment(topup["payment_id"])
        metadata = payment.get("metadata") or {}
        if (str(payment.get("id")) != topup["payment_id"]
                or str(metadata.get("topup_id")) != str(order_id)
                or str(metadata.get("telegram_id")) != str(callback.from_user.id)):
            raise YooKassaError("Данные платежа не совпали с заявкой.")
        if payment.get("status") == "succeeded":
            paid_amount = yookassa.paid_amount(payment)
            if paid_amount != topup["amount"]:
                raise YooKassaError("Сумма платежа не совпала с заявкой.")
            credited, balance_now = await db.credit_topup(
                order_id, callback.from_user.id, topup["payment_id"], paid_amount, "RUB")
            if credited:
                await edit_callback_screen(callback,
                    f"✅ Оплата подтверждена. На баланс зачислено {paid_amount} RUB.\n"
                    f"Баланс: {balance_now} RUB.", reply_markup=profile_menu())
                return await callback.answer("Баланс пополнен")
            return await callback.answer("Платёж уже был зачислен.", show_alert=True)
        if payment.get("status") == "canceled":
            await db.close_topup(order_id, "canceled")
            await edit_callback_screen(callback, "❌ Платёж отменён.", reply_markup=topup_menu())
            return await callback.answer("Платёж отменён")
        await callback.answer("Платёж ещё обрабатывается. Проверь чуть позже.", show_alert=True)
    except (YooKassaError, ValueError):
        logging.exception("YooKassa payment verification failed for topup %s", order_id)
        await callback.answer("Не удалось подтвердить оплату. Попробуй позже.", show_alert=True)


@dp.callback_query(F.data == "subscription")
async def subscription(callback: CallbackQuery):
    sub = await db.latest_subscription(callback.from_user.id)
    if not sub:
        text = "👤 Моя подписка\n\nПока нет активной подписки."
    else:
        active = subscription_active(sub)
        status = "✅ Активна" if active else "⌛ Истекла"
        text = f"👤 Моя подписка\n\n{status}\nДействует до: {format_expiry(sub['expires_at'])}"
    await edit_callback_screen(callback, text, reply_markup=subscription_menu(bool(sub and subscription_active(sub))))
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy(callback: CallbackQuery):
    plan = get_plan(callback.data.split(":", 1)[1])
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    try:
        await db.change_balance(callback.from_user.id, -plan.price, f"purchase:{plan.code}")
    except ValueError:
        await callback.answer("Недостаточно средств. Пополни баланс или пригласи друга.", show_alert=True)
        return
    try:
        starts_at, expires_at = await db.next_subscription_period(callback.from_user.id, plan.days)
        previous = await db.latest_subscription(callback.from_user.id)
        if previous and previous["panel_client_id"] and previous["connection_uri"]:
            try:
                client_id = await provider.set_expiry(previous["panel_client_id"], previous["connection_uri"], expires_at)
                credentials = {"client_id": client_id, "subscription_url": previous["connection_uri"]}
            except PanelRecordNotFound:
                credentials = await provider.provision(callback.from_user.id, expires_at)
        else:
            credentials = await provider.provision(callback.from_user.id, expires_at)
        await db.record_subscription(callback.from_user.id, plan.code, starts_at, expires_at,
                                     credentials["client_id"], credentials["subscription_url"])
    except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError) as exc:
        logging.exception("Plan purchase provisioning failed for %s", callback.from_user.id)
        await db.change_balance(callback.from_user.id, plan.price, f"refund:{plan.code}")
        if isinstance(exc, PanelError):
            detail = str(exc)
        elif isinstance(exc, httpx.HTTPStatusError):
            detail = f"3x-ui вернула HTTP {exc.response.status_code}"
        else:
            detail = f"ошибка соединения с 3x-ui ({type(exc).__name__})"
        await callback.answer(
            f"Не удалось выдать VPN. Списание отменено. Причина: {detail[:180]}",
            show_alert=True)
        return
    await edit_callback_screen(callback,
        f"✅ Тариф «{plan.title}» активирован до {format_expiry(expires_at.isoformat())}.\n\n"
        "Открой профиль или раздел подписки, чтобы получить ссылку.", reply_markup=back_menu())
    await callback.answer("Тариф куплен")


async def register_commands(bot: Bot) -> None:
    """Publish the bot menu, retrying transient Telegram API failures."""
    commands = [
        BotCommand(command="start", description="Открыть главное меню"),
        BotCommand(command="help", description="Инструкция и помощь"),
    ]
    admin_commands = [
        BotCommand(command="inbounds", description="Список подключений 3x-ui"),
        BotCommand(command="issue", description="Выдать подписку пользователю"),
        BotCommand(command="revoke", description="Отключить подписку пользователя"),
        BotCommand(command="addbalance", description="Начислить баланс"),
        BotCommand(command="stats", description="Статистика бота"),
        BotCommand(command="myid", description="Показать Telegram ID"),
    ]
    delay = 2
    while True:
        try:
            await bot.set_my_commands(commands)
            for admin_id in settings.admins:
                await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=admin_id))
            logging.info("Telegram bot commands registered")
            return
        except Exception:
            logging.exception("Could not register Telegram commands; retrying in %s seconds", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def main():
    if not settings.bot_token:
        raise SystemExit("Укажите BOT_TOKEN в .env (создайте бота через @BotFather).")
    await db.init()
    bot = Bot(settings.bot_token)
    try:
        await register_commands(bot)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
