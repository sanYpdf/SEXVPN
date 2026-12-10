import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, BotCommandScopeChat, CallbackQuery, Message

from .config import settings
from .db import Database
from .keyboards import back_menu, bottom_menu, home_actions, subscription_menu, support_menu
from .panel import PanelError, PanelNotConfigured, PanelRecordNotFound, provider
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


def home_text(first_name: str = "") -> str:
    greeting = f"Привет, {html.escape(first_name)}! 👋\n\n" if first_name else ""
    return (
        f"{greeting}<b>⚡️ SEXVPN</b>\n"
        "Быстрый доступ к VPN — в одном месте.\n\n"
        "🎁 <b>Новым пользователям — 3 дня в подарок</b>\n"
        "💌 Приглашай друзей и получай по 30 дней за каждого.\n\n"
        "Выбери нужный раздел кнопками ниже."
    )


@dp.message(CommandStart())
async def start(message: Message):
    payload = (message.text or "").split(maxsplit=1)
    referrer_id = None
    if len(payload) > 1 and payload[1].startswith("ref_") and payload[1][4:].isdigit():
        referrer_id = int(payload[1][4:])
    is_new = await db.upsert_user(message.from_user, referrer_id)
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

    referral = await db.pending_referral(message.from_user.id)
    if referral:
        await db.queue_referral_reward(message.from_user.id)

    if await db.referral_reward_pending(message.from_user.id):
            referrer_id = await db.referral_reward_referrer(message.from_user.id)
            if not referrer_id:
                return await message.answer(home_text(message.from_user.first_name or ""),
                                            parse_mode="HTML", reply_markup=home_actions())
            try:
                ref_user = await db.get_user(referrer_id)
                if ref_user:
                    prev = await db.latest_subscription(referrer_id)
                    if prev and prev["panel_client_id"] and prev["connection_uri"]:
                        try:
                            client_id = await provider.set_expiry(prev["panel_client_id"], prev["connection_uri"],
                                                                  max(datetime.now(timezone.utc), datetime.fromisoformat(prev["expires_at"])) + timedelta(days=30))
                            ref_credentials = {"client_id": client_id, "subscription_url": prev["connection_uri"]}
                        except PanelRecordNotFound:
                            ref_credentials = await provider.provision(referrer_id, datetime.now(timezone.utc) + timedelta(days=30))
                    else:
                        ref_credentials = await provider.provision(referrer_id, datetime.now(timezone.utc) + timedelta(days=30))
                    expiry = await db.add_trial_subscription(referrer_id, "referral-30d", 30,
                                                              ref_credentials["client_id"], ref_credentials["subscription_url"])
                    if await db.complete_referral_reward(message.from_user.id, expiry):
                        await message.bot.send_message(referrer_id,
                            f"🎉 Друг присоединился по твоей ссылке! Начислено 30 дней VPN.\nПодписка действует до {format_expiry(expiry.isoformat())}.",
                            reply_markup=bottom_menu())
                if await db.referral_reward_pending(message.from_user.id):
                    trial_message += "\n\nПриглашение сохранено. Бонус 30 дней начислится после настройки VPN-сервера."
            except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
                logging.exception("Could not apply referral reward for %s", referrer_id)
                trial_message += "\n\nПриглашение сохранено, но бонус активируется после настройки VPN-сервера администратором."
    await message.answer(home_text(message.from_user.first_name or "") + trial_message,
                         parse_mode="HTML", reply_markup=home_actions())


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
        text += "\n\nАдминистратор: /inbounds, /issue <telegram_id> <дней>, /addbalance <telegram_id> <сумма>, /stats"
    await message.answer(text, reply_markup=bottom_menu())


@dp.message(F.text.in_({"⚡ Подключить VPN", "⚡ Подключить"}))
async def menu_connect(message: Message):
    sub = await db.latest_subscription(message.from_user.id)
    if not sub or not subscription_active(sub) or not sub["connection_uri"]:
        return await message.answer(
            "🔐 Подписка пока не активна. После оформления тарифа здесь появится твоя персональная ссылка.",
            reply_markup=bottom_menu())
    link = html.escape(sub["connection_uri"])
    await message.answer(
        "🔗 <b>Твоя персональная ссылка подписки</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Скопируй ссылку и добавь её в VPN-приложение через «Добавить подписку». "
        "Не пересылай её другим — она даёт доступ к твоим серверам.",
        parse_mode="HTML", reply_markup=bottom_menu())


@dp.message(F.text.in_({"👤 Моя подписка", "👤 Подписка"}))
async def menu_subscription(message: Message):
    sub = await db.latest_subscription(message.from_user.id)
    if not sub:
        text = "👤 Моя подписка\n\nПока нет активной подписки."
    else:
        active = subscription_active(sub)
        status = "✅ Активна" if active else "⌛ Истекла"
        text = f"👤 Моя подписка\n\n{status}\nДействует до: {format_expiry(sub['expires_at'])}"
    await message.answer(text, reply_markup=bottom_menu())


@dp.message(F.text == "📦 Тарифы")
async def menu_plans(message: Message):
    periods = "\n".join(f"• {plan.title}" for plan in PLANS)
    await message.answer(
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nЦены и покупка появятся здесь после подключения оплаты.",
        reply_markup=bottom_menu())


@dp.message(F.text.in_({"📲 Как подключить", "📲 Инструкция"}))
async def menu_guide(message: Message):
    await message.answer(
        "📲 Как подключить VPN\n\n"
        "1. Открой «Моя подписка» и получи персональную ссылку.\n"
        "2. В VPN-приложении нажми «+» или «Добавить подписку».\n"
        "3. Вставь ссылку, сохрани её и обнови список серверов.\n"
        "4. Выбери сервер и подключись.\n\n"
        "Если серверы не появились, обнови подписку ещё раз.",
        reply_markup=bottom_menu())


@dp.message(F.text == "🆘 Помощь")
async def menu_support(message: Message):
    if settings.support_username.strip():
        text = "🆘 Поддержка\n\nОпиши устройство, VPN-приложение и текст ошибки — так мы быстрее разберёмся."
    else:
        text = "🆘 Помощь\n\nСначала попробуй обновить подписку, выбрать другой сервер и перезапустить приложение.\n\nКонтакт поддержки пока не настроен."
    await message.answer(text, reply_markup=support_menu())


@dp.message(F.text == "🎁 Пригласить")
async def menu_referral(message: Message):
    await send_referral(message.bot, message.chat.id, message.from_user.id, reply_markup=bottom_menu())


async def send_referral(bot: Bot, chat_id: int, telegram_id: int, reply_markup=None):
    me = await bot.get_me()
    count = await db.referral_stats(telegram_id)
    text = ("🎁 <b>Пригласи друга — получи 30 дней VPN</b>\n\n"
            "Поделись ссылкой ниже. Когда новый пользователь впервые запустит бота, "
            "тебе автоматически начислят 30 дней.\n\n"
            f"👥 Приглашено друзей: <b>{count}</b>\n"
            f"🔗 <code>https://t.me/{me.username}?start=ref_{telegram_id}</code>")
    await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=reply_markup)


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
            "Добавь ссылку подписки в VPN-приложение (считай её паролем):\n" + credentials["subscription_url"])
    except Exception:
        logging.exception("Provisioned VPN but could not message telegram user %s", telegram_id)
        return await message.answer(f"Подписка создана в 3x-ui, но бот не смог написать пользователю.\n"
                                    f"Отправь ссылку подписки ему безопасно:\n{credentials['subscription_url']}")
    await message.answer(f"Выдана индивидуальная подписка Telegram ID {telegram_id}: {credentials['node_count']} узлов, до {expiry_text}.")


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery):
    await callback.message.edit_text(home_text(), reply_markup=home_actions(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "connect")
async def connect(callback: CallbackQuery):
    sub = await db.latest_subscription(callback.from_user.id)
    if not sub or not subscription_active(sub) or not sub["connection_uri"]:
        await callback.message.edit_text(
            "🔐 Подписка пока не активна.\n\n"
            "После оформления тарифа здесь появится твоя персональная ссылка. "
            "Покупка тарифов пока настраивается.", reply_markup=None)
        return await callback.answer()
    link = html.escape(sub["connection_uri"])
    await callback.message.answer(
        "🔗 <b>Твоя персональная ссылка подписки</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Скопируй ссылку и добавь её в VPN-приложение через «Добавить подписку». "
        "Не пересылай её другим — она даёт доступ к твоим серверам.", parse_mode="HTML")
    await callback.message.edit_text("✅ Ссылка отправлена отдельным сообщением.", reply_markup=None)
    await callback.answer()


@dp.callback_query(F.data == "guide")
async def guide(callback: CallbackQuery):
    await callback.message.edit_text(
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
    await callback.message.edit_text(text, reply_markup=support_menu())
    await callback.answer()


@dp.callback_query(F.data == "balance")
async def balance(callback: CallbackQuery):
    user = await db.get_user(callback.from_user.id)
    await callback.message.edit_text(f"Баланс: {user['balance'] if user else 0} {settings.currency}", reply_markup=None)
    await callback.answer()


@dp.callback_query(F.data == "plans")
async def plans(callback: CallbackQuery):
    periods = "\n".join(f"• {plan.title}" for plan in PLANS)
    await callback.message.edit_text(
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nОплата тарифов появится после подключения платёжной системы.", reply_markup=back_menu())
    await callback.answer()


@dp.callback_query(F.data == "referral")
async def referral(callback: CallbackQuery):
    await send_referral(callback.bot, callback.message.chat.id, callback.from_user.id)
    await callback.answer()


@dp.callback_query(F.data == "topup")
async def topup(callback: CallbackQuery):
    await callback.message.edit_text("💳 Пополнение появится здесь после подключения оплаты.", reply_markup=None)
    await callback.answer()


@dp.callback_query(F.data == "subscription")
async def subscription(callback: CallbackQuery):
    sub = await db.latest_subscription(callback.from_user.id)
    if not sub:
        text = "👤 Моя подписка\n\nПока нет активной подписки."
    else:
        active = subscription_active(sub)
        status = "✅ Активна" if active else "⌛ Истекла"
        text = f"👤 Моя подписка\n\n{status}\nДействует до: {format_expiry(sub['expires_at'])}"
    await callback.message.edit_text(text, reply_markup=subscription_menu(bool(sub and subscription_active(sub))))
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy(callback: CallbackQuery):
    plan = get_plan(callback.data.split(":", 1)[1])
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    await callback.answer("Оплата тарифов скоро появится в боте.", show_alert=True)


async def register_commands(bot: Bot) -> None:
    """Publish the bot menu, retrying transient Telegram API failures."""
    commands = [
        BotCommand(command="start", description="Открыть главное меню"),
        BotCommand(command="help", description="Инструкция и помощь"),
    ]
    admin_commands = [
        BotCommand(command="inbounds", description="Список подключений 3x-ui"),
        BotCommand(command="issue", description="Выдать подписку пользователю"),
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
