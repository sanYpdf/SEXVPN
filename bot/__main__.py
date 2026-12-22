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
from .keyboards import back_menu, guide_menu, home_actions, support_menu, plans_menu, connection_menu, my_vpn_menu, plan_payment_menu, payment_unavailable_menu
from .panel import PanelError, PanelNotConfigured, PanelRecordNotFound, provider
from .platega import PlategaError, platega
from .plans import MAX_TRANSACTION_AMOUNT, PLANS, get_plan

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
        "🎁 <b>ПОДАРОК НОВИЧКАМ</b> — первые 3 дня бесплатно\n"
        "💌 <b>Приглашай друзей</b> — +20 дней подписки за каждого\n\n"
        "Выбери нужный раздел кнопками ниже."
    )


def my_vpn_text(user, sub) -> str:
    text = ("🔐 <b>Мой VPN</b>\n\n"
            f"👤 Имя: {html.escape(user.full_name or '')}\n"
            f"🆔 Telegram ID: <code>{user.id}</code>\n\n")
    if not sub:
        return text + "📦 Подписка: не активна. Выбери тариф ниже."
    if not subscription_active(sub):
        return text + (f"📦 Подписка: ⌛ срок истёк {format_expiry(sub['expires_at'])}.\n"
                       "Выбери тариф ниже, чтобы продлить доступ.")
    text += f"📦 Подписка: ✅ активна до {format_expiry(sub['expires_at'])}."
    if sub["connection_uri"]:
        text += ("\n\n🔗 <b>Ссылка для Happ</b>\n"
                 f"<code>{html.escape(sub['connection_uri'])}</code>\n\n"
                 "Скопируй ссылку и добавь её в Happ. Не пересылай её другим — она даёт доступ к VPN.")
    return text


async def refresh_profile_subscription_link(sub):
    if not sub or not sub["connection_uri"]:
        return sub
    try:
        fresh_url = await provider.current_subscription_url(sub["connection_uri"])
    except (PanelNotConfigured, PanelError, httpx.HTTPError):
        logging.exception("Could not refresh subscription URL for Telegram user %s", sub["telegram_id"])
        return sub
    if fresh_url != sub["connection_uri"]:
        await db.update_subscription_url(sub["id"], fresh_url)
        sub = dict(sub)
        sub["connection_uri"] = fresh_url
    return sub


def happ_guide_text() -> str:
    return (
        "📲 <b>Установка Happ и подключение</b>\n\n"
        "<b>Скачать Happ</b>\n"
        "iPhone / iPad: "
        '<a href="https://apps.apple.com/ru/app/happ-lite/id6799917773">App Store (Россия)</a> · '
        '<a href="https://apps.apple.com/us/app/happ-proxy-utility/id6504287215">App Store (другие регионы)</a>\n'
        "Mac: "
        '<a href="https://apps.apple.com/ru/app/happ-proxy-utility/id6783623643">App Store</a> · '
        '<a href="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/Happ.macOS.universal.dmg">DMG для Mac</a>\n'
        "Android: "
        '<a href="https://play.google.com/store/apps/details?id=com.happproxy">Google Play</a> · '
        '<a href="https://github.com/Happ-proxy/happ-android/releases/latest/download/Happ.apk">APK</a>\n'
        "Windows: "
        '<a href="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe">x64</a> · '
        '<a href="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.arm64.exe">ARM64</a>\n\n'
        "Happ — приложение-клиент; ссылка и доступ к серверам находятся в разделе «Мой VPN» этого бота.\n\n"
        "<b>Как добавить подписку</b>\n"
        "1. Установи Happ по ссылке для своего устройства.\n"
        "2. Вернись в бот → «Мой VPN» и скопируй персональную ссылку.\n"
        "3. Открой Happ, нажми «+» и выбери добавление подписки или импорт из буфера обмена. "
        "Если появится запрос, разреши приложению вставить ссылку.\n"
        "4. Выбери сервер и включи подключение. При первом подключении подтверди системный запрос.\n\n"
        "Если серверы не появились, обнови список или добавь ссылку заново из раздела «Мой VPN»."
    )


async def apply_referral_reward(bot: Bot, referred_id: int, referrer_id: int):
    if not await db.claim_referral_reward(referred_id, referrer_id):
        return
    try:
        starts_at, expires_at = await db.next_subscription_period(referrer_id, 20)
        previous = await db.latest_subscription(referrer_id)
        if previous and previous["panel_client_id"] and previous["connection_uri"]:
            try:
                client_id = await provider.set_expiry(
                    previous["panel_client_id"], previous["connection_uri"], expires_at)
                credentials = {"client_id": client_id, "subscription_url": previous["connection_uri"]}
            except PanelRecordNotFound:
                credentials = await provider.provision(referrer_id, expires_at)
        else:
            credentials = await provider.provision(referrer_id, expires_at)
        await db.record_subscription(referrer_id, "referral-20d", starts_at, expires_at,
                                     credentials["client_id"], credentials["subscription_url"])
        await db.complete_referral_reward(referred_id, referrer_id)
        try:
            await bot.send_message(
                referrer_id,
                f"🎉 Друг присоединился по твоей ссылке! К подписке добавлено 20 дней.\n"
                f"Новый срок: {format_expiry(expires_at.isoformat())}.",
                reply_markup=connection_menu())
        except Exception:
            logging.info("Could not notify referrer %s", referrer_id)
    except Exception:
        try:
            await db.release_referral_reward(referred_id, referrer_id)
        except Exception:
            logging.exception("Could not release referral reward claim for %s", referred_id)
        logging.exception("Could not grant referral subscription to %s", referrer_id)


async def retry_pending_referral_rewards(bot: Bot):
    while True:
        try:
            await db.reset_stale_referral_rewards()
            for referred_id, referrer_id in await db.pending_referral_pairs():
                await apply_referral_reward(bot, referred_id, referrer_id)
        except Exception:
            logging.exception("Could not retry pending referral rewards")
        await asyncio.sleep(60)


async def repair_active_subscription(telegram_id: int):
    sub = await db.latest_subscription(telegram_id)
    if not subscription_active(sub):
        return
    expires_at = datetime.fromisoformat(sub["expires_at"])
    if sub["panel_client_id"] and sub["connection_uri"]:
        try:
            client_id = await provider.set_expiry(
                sub["panel_client_id"], sub["connection_uri"], expires_at)
            if client_id == sub["panel_client_id"]:
                return
            credentials = {"client_id": client_id, "subscription_url": sub["connection_uri"]}
        except PanelRecordNotFound:
            credentials = await provider.provision(telegram_id, expires_at)
    else:
        credentials = await provider.provision(telegram_id, expires_at)
    await db.record_subscription(
        telegram_id, sub["plan_code"], datetime.fromisoformat(sub["starts_at"]), expires_at,
        credentials["client_id"], credentials["subscription_url"])


async def notify_expired_subscriptions(bot: Bot):
    while True:
        try:
            for sub in await db.pending_expired_subscriptions():
                try:
                    await bot.send_message(
                        sub["telegram_id"],
                        "⏳ Срок подписки закончился. Выбери тариф, чтобы продлить доступ:",
                        reply_markup=plans_menu(PLANS))
                except TelegramAPIError:
                    logging.info("Could not send expiration notice to %s", sub["telegram_id"])
                finally:
                    await db.mark_expiration_notified(sub["id"])
        except Exception:
            logging.exception("Could not process expired subscription notices")
        await asyncio.sleep(60)


@dp.message(CommandStart())
async def start(message: Message):
    payload = (message.text or "").split(maxsplit=1)
    referrer_id = None
    if len(payload) > 1 and payload[1].startswith("ref_") and payload[1][4:].isdigit():
        referrer_id = int(payload[1][4:])
    is_new = await db.upsert_user(message.from_user, referrer_id)
    await delete_previous_screen(message.bot, message.chat.id, message.from_user.id)
    trial_message = ""
    trial_activated = False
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
            trial_activated = True
            trial_message = (f"\n\n✅ Твои <b>3 бесплатных дня</b> активированы до {format_expiry(expiry.isoformat())}."
                             "\nОткрой «Мой VPN», чтобы получить ссылку.")
        except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
            logging.exception("Could not provision initial trial for %s", message.from_user.id)
            trial_message = "\n\n🎁 Три бесплатных дня уже ждут тебя. Для их активации администратору нужно настроить VPN-сервер."

    referred_by = await db.pending_referral_inviter(message.from_user.id)
    if referred_by:
        await apply_referral_reward(message.bot, message.from_user.id, referred_by)
    for referred_id in await db.pending_referrals_for(message.from_user.id):
        await apply_referral_reward(message.bot, referred_id, message.from_user.id)
    try:
        await repair_active_subscription(message.from_user.id)
    except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
        logging.exception("Could not repair subscription client for %s", message.from_user.id)
    caption = home_text(message.from_user.first_name or "") + trial_message
    banner = Path(settings.banner_image_path)
    if banner.is_file():
        sent = await message.answer_photo(FSInputFile(banner), caption=caption, parse_mode="HTML",
                                          reply_markup=connection_menu() if trial_activated else home_actions())
    else:
        sent = await message.answer(caption, parse_mode="HTML",
                                    reply_markup=connection_menu() if trial_activated else home_actions())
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
        "Чтобы посмотреть срок, получить ссылку или продлить доступ, открой раздел «Мой VPN». "
        "Затем добавь её в своё VPN-приложение как подписку и обнови список серверов.\n\n"
        "Если не подключается: обнови подписку, выбери другой сервер и перезапусти приложение.\n\n"
        "Команды: /start, /help"
    )
    if message.from_user.id in settings.admins:
        text += ("\n\nАдминистратор: /inbounds, /issue <telegram_id> <дней>, "
                 "/revoke <telegram_id>, /delete_subscriptions <telegram_id>, "
                 "/gift3 (подарить всем 3 дня), /users [страница], /stats")
    await send_screen(message, text, reply_markup=home_actions())


@dp.message(F.text.in_({"🔐 Мой VPN", "⚡ VPN", "⚡ Подключить VPN", "⚡ Подключить"}))
async def menu_connect(message: Message):
    try:
        await repair_active_subscription(message.from_user.id)
    except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
        logging.exception("Could not sync enabled inbounds for %s", message.from_user.id)
    sub = await db.latest_subscription(message.from_user.id)
    await send_screen(message, my_vpn_text(message.from_user, sub),
                      parse_mode="HTML", reply_markup=my_vpn_menu())


@dp.message(F.text.in_({"🔥 Купить VPN", "📦 Тарифы"}))
async def menu_plans(message: Message):
    periods = "\n".join(f"• {plan.title} — {plan.price} {settings.currency}" for plan in PLANS)
    await send_screen(message,
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nВыбери тариф для прямой оплаты.",
        reply_markup=plans_menu(PLANS))


@dp.message(F.text.in_({"📲 Как подключить", "📲 Инструкция"}))
async def menu_guide(message: Message):
    await send_screen(message, happ_guide_text(), parse_mode="HTML", reply_markup=guide_menu())


@dp.message(F.text == "🆘 Помощь")
async def menu_support(message: Message):
    if settings.support_username.strip():
        text = "🆘 Поддержка\n\nОпиши устройство, VPN-приложение и текст ошибки — так мы быстрее разберёмся."
    else:
        text = "🆘 Помощь\n\nСначала попробуй обновить подписку, выбрать другой сервер и перезапустить приложение.\n\nКонтакт поддержки пока не настроен."
    await send_screen(message, text, reply_markup=support_menu())


@dp.message(F.text.in_({"🎁 Рефералы", "🎁 Пригласить"}))
async def menu_referral(message: Message):
    await send_referral(message.bot, message.chat.id, message.from_user.id, reply_markup=back_menu())


async def send_referral(bot: Bot, chat_id: int, telegram_id: int, reply_markup=None):
    me = await bot.get_me()
    count = await db.referral_stats(telegram_id)
    text = ("🎁 <b>Пригласи друга — получи +20 дней подписки</b>\n\n"
            "Поделись ссылкой ниже. Когда новый пользователь впервые запустит бота, "
            "твой срок подписки автоматически увеличится на 20 дней. Если подписки ещё нет, "
            "для тебя активируются бесплатные 20 дней.\n\n"
            f"👥 Приглашено друзей: <b>{count}</b>\n"
            f"🔗 <code>https://t.me/{me.username}?start=ref_{telegram_id}</code>")
    await delete_previous_screen(bot, chat_id, telegram_id)
    sent = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=reply_markup)
    await db.set_last_message_id(telegram_id, sent.message_id)
    return sent


@dp.message(Command("myid"))
async def my_id(message: Message):
    await message.answer(f"Твой Telegram ID: {message.from_user.id}")


@dp.message(Command("stats"))
async def stats(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    users, active = await db.stats()
    await message.answer(f"Пользователей: {users}\nАктивных подписок: {active}")


@dp.message(Command("users"))
async def list_registered_users(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    args = (message.text or "").split()
    if len(args) > 2 or (len(args) == 2 and not args[1].isdigit()):
        return await message.answer("Формат: /users [страница]")
    page = int(args[1]) if len(args) == 2 else 1
    if page < 1:
        return await message.answer("Номер страницы должен быть больше нуля.")

    page_size = 25
    total, users = await db.users_page(page_size, (page - 1) * page_size)
    pages = max(1, (total + page_size - 1) // page_size)
    if page > pages:
        return await message.answer(f"Страницы {page} нет. Всего страниц: {pages}.")
    lines = [f"👥 <b>Зарегистрированы в боте: {total}</b> · страница {page}/{pages}"]
    for index, user in enumerate(users, start=(page - 1) * page_size + 1):
        name = html.escape((user["first_name"] or "—").replace("\n", " ")[:64])
        username = f" · @{html.escape(user['username'])}" if user["username"] else ""
        registered = format_expiry(user["created_at"])
        lines.append(f"\n{index}. {name}{username}\nID: <code>{user['telegram_id']}</code> · {registered}")
    await message.answer("\n".join(lines), parse_mode="HTML")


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


@dp.message(Command("delete_subscriptions"))
async def delete_user_subscriptions(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    args = (message.text or "").split()
    if len(args) != 2 or not args[1].isdigit():
        return await message.answer("Формат: /delete_subscriptions <telegram_id>")

    telegram_id = int(args[1])
    if not await db.get_user(telegram_id):
        return await message.answer("Пользователь не зарегистрирован в боте.")
    subscriptions = await db.subscriptions_for(telegram_id)
    if not subscriptions:
        return await message.answer("У пользователя нет сохранённых подписок.")

    panel_clients = {}
    for sub in subscriptions:
        if sub["panel_client_id"]:
            panel_clients.setdefault(sub["panel_client_id"], sub["connection_uri"] or "")
    removed_clients = 0
    missing_clients = 0
    for client_id, subscription_url in panel_clients.items():
        try:
            await provider.delete_client(client_id, subscription_url)
            removed_clients += 1
        except PanelRecordNotFound:
            missing_clients += 1
        except (PanelError, httpx.HTTPError) as exc:
            logging.exception("Could not delete 3x-ui client for Telegram user %s", telegram_id)
            return await message.answer(
                f"Не удалось удалить профили 3x-ui. Записи в базе сохранены; повтори команду после исправления ошибки.\n{exc}")

    deleted_rows = await db.delete_all_subscriptions(telegram_id)
    await message.answer(
        f"Удалено подписок пользователя {telegram_id}: {deleted_rows}.\n"
        f"Профилей удалено из 3x-ui: {removed_clients}; уже отсутствовало: {missing_clients}.")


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
    lines.extend(f"{item.get('id', item.get('inboundId', '?'))} — {item.get('protocol') or item.get('type') or '?'} — {item.get('remark') or item.get('tag') or item.get('name') or '(без названия)'}"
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
                    "node_count": await provider.subscription_link_count(previous["connection_uri"]),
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


@dp.message(Command("gift3"))
async def gift_three_days_to_all(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")
    user_ids = await db.all_user_ids()
    if not user_ids:
        return await message.answer("В боте пока нет зарегистрированных пользователей.")

    gifted = 0
    failed = []
    for telegram_id in user_ids:
        try:
            starts_at, expires_at = await db.next_subscription_period(telegram_id, 3)
            previous = await db.latest_subscription(telegram_id)
            if previous and previous["panel_client_id"] and previous["connection_uri"]:
                try:
                    client_id = await provider.set_expiry(
                        previous["panel_client_id"], previous["connection_uri"], expires_at)
                    credentials = {"client_id": client_id, "subscription_url": previous["connection_uri"]}
                except PanelRecordNotFound:
                    credentials = await provider.provision(telegram_id, expires_at)
            else:
                credentials = await provider.provision(telegram_id, expires_at)
            await db.record_subscription(telegram_id, "gift-3d", starts_at, expires_at,
                                         credentials["client_id"], credentials["subscription_url"])
            gifted += 1
            try:
                await message.bot.send_message(
                    telegram_id,
                    "🎁 Небольшой подарок для тебя! Мы дарим 3 дня VPN-подписки. "
                    "Желаем тебе отличного дня!\n\n"
                    f"Подписка активна до {format_expiry(expires_at.isoformat())}. "
                    "Ссылка доступна в разделе «Мой VPN».",
                    reply_markup=connection_menu())
            except TelegramAPIError:
                logging.info("Gifted subscription to %s, but could not deliver gift message", telegram_id)
        except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
            logging.exception("Could not gift subscription to Telegram user %s", telegram_id)
            failed.append(telegram_id)
        await asyncio.sleep(0.05)

    report = f"🎁 Подарок обработан. Выдано 3 дня: {gifted} из {len(user_ids)}."
    if failed:
        report += "\nНе удалось выдать пользователям: " + ", ".join(map(str, failed[:20]))
        if len(failed) > 20:
            report += f" и ещё {len(failed) - 20}."
    await message.answer(report)

@dp.message(Command("broadcast"))
async def broadcast(message: Message):
    if message.from_user.id not in settings.admins:
        return await message.answer("Команда доступна только администратору.")

    # Текст рассылки: всё, что идёт после "/broadcast "
    text = (message.text or "").split(maxsplit=1)
    if len(text) < 2 or not text[1].strip():
        return await message.answer(
            "Формат: /broadcast <текст сообщения>\n"
            "Пример: /broadcast Всем привет! Сегодня скидка 20%."
        )
    broadcast_text = text[1].strip()

    user_ids = await db.all_user_ids()
    if not user_ids:
        return await message.answer("В боте пока нет зарегистрированных пользователей.")

    sent = 0
    failed = []
    blocked = 0

    for telegram_id in user_ids:
        try:
            await message.bot.send_message(
                telegram_id,
                broadcast_text,
                parse_mode="HTML",
                reply_markup=home_actions(),
            )
            sent += 1
        except TelegramAPIError as exc:
            # 403 — пользователь заблокировал бота / удалил чат
            if "Forbidden" in str(exc) or "blocked" in str(exc).lower():
                blocked += 1
            else:
                failed.append(telegram_id)
                logging.warning("Broadcast failed for %s: %s", telegram_id, exc)
        except Exception:
            failed.append(telegram_id)
            logging.exception("Broadcast failed for %s", telegram_id)
        # Небольшая пауза, чтобы не упереться в лимиты Telegram (~30 msg/sec)
        await asyncio.sleep(0.05)

    report = (
        f"📢 Рассылка завершена.\n"
        f"Всего пользователей: {len(user_ids)}\n"
        f"Доставлено: {sent}\n"
        f"Заблокировали бота: {blocked}\n"
        f"Ошибок: {len(failed)}"
    )
    if failed:
        report += "\nНе доставлено ID: " + ", ".join(map(str, failed[:20]))
        if len(failed) > 20:
            report += f" и ещё {len(failed) - 20}."
    await message.answer(report)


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


@dp.callback_query(F.data == "payment_unavailable")
async def payment_unavailable(callback: CallbackQuery):
    await edit_callback_screen(
        callback,
        "Извините, оплата подписки картой или через СБП временно приостановлена.\n\n"
        "Чтобы продлить VPN, напишите нашему менеджеру — он поможет оформить продление.\n\n"
        "Спасибо за понимание!",
        reply_markup=support_menu())
    await callback.answer()


@dp.callback_query(F.data == "connect")
async def connect(callback: CallbackQuery):
    try:
        await repair_active_subscription(callback.from_user.id)
    except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError):
        logging.exception("Could not sync enabled inbounds for %s", callback.from_user.id)
    sub = await db.latest_subscription(callback.from_user.id)
    sub = await refresh_profile_subscription_link(sub)
    await edit_callback_screen(callback, my_vpn_text(callback.from_user, sub),
                               parse_mode="HTML", reply_markup=my_vpn_menu())
    await callback.answer()


@dp.callback_query(F.data == "guide")
async def guide(callback: CallbackQuery):
    await edit_callback_screen(callback, happ_guide_text(),
                               parse_mode="HTML", reply_markup=guide_menu())
    await callback.answer()


@dp.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    if settings.support_username.strip():
        text = "🆘 Поддержка\n\nОпиши устройство, VPN-приложение и текст ошибки — так мы быстрее разберёмся."
    else:
        text = "🆘 Помощь\n\nСначала попробуй обновить подписку, выбрать другой сервер и перезапустить приложение.\n\nКонтакт поддержки пока не настроен."
    await edit_callback_screen(callback, text, reply_markup=support_menu())
    await callback.answer()


@dp.callback_query(F.data == "plans")
async def plans(callback: CallbackQuery):
    periods = "\n".join(f"• {plan.title} — {plan.price} {settings.currency}" for plan in PLANS)
    await edit_callback_screen(callback,
        "📦 Тарифы SEXVPN\n\n" + periods +
        "\n\nВыбери тариф для прямой оплаты.",
        reply_markup=plans_menu(PLANS))
    await callback.answer()


@dp.callback_query(F.data == "referral")
async def referral(callback: CallbackQuery):
    me = await callback.bot.get_me()
    count = await db.referral_stats(callback.from_user.id)
    text = ("🎁 <b>Пригласи друга — получи +20 дней подписки</b>\n\n"
            "Поделись ссылкой ниже. Когда новый пользователь впервые запустит бота, "
            "твой срок подписки автоматически увеличится на 20 дней. Если подписки ещё нет, "
            "для тебя активируются бесплатные 20 дней.\n\n"
            f"👥 Приглашено друзей: <b>{count}</b>\n"
            f"🔗 <code>https://t.me/{me.username}?start=ref_{callback.from_user.id}</code>")
    await edit_callback_screen(callback, text, parse_mode="HTML", reply_markup=back_menu())
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy(callback: CallbackQuery):
    plan = get_plan(callback.data.split(":", 1)[1])
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    if plan.price > MAX_TRANSACTION_AMOUNT:
        return await callback.answer("Стоимость тарифа превышает лимит одной транзакции.", show_alert=True)
    links = (
        '<a href="https://telegra.ph/Politika-konfidencialnosti-12-14-98">Политика конфиденциальности</a> · '
        '<a href="https://telegra.ph/Polzovatelskoe-soglashenie-12-14-73">Пользовательское соглашение</a>'
    )
    if not platega.configured:
        await edit_callback_screen(callback,
            f"🧾 <b>Тариф: {html.escape(plan.title)}</b>\n"
            f"Срок: <b>{plan.days} дней</b>\n"
            f"К оплате: <b>{plan.price} ₽</b>\n\n"
            "Вы покупаете доступ к VPN-подписке на указанный срок. Если подписка ещё активна, "
            "новые дни добавятся к её окончанию.\n\n"
            f"{links}\n\n"
            "Нажимая «Оплатить», вы соглашаетесь с Пользовательским соглашением и подтверждаете "
            "ознакомление с Политикой конфиденциальности.",
            reply_markup=payment_unavailable_menu(plan.price), parse_mode="HTML")
        return await callback.answer()
    # Platega supports a stable Telegram-based payer identifier; no email is requested from the user.
    payer_identifier = f"{callback.from_user.id}@telegram.org"
    order_id = await db.create_plan_order(
        callback.from_user.id, plan.code, plan.price, payer_identifier)
    try:
        bot_user = await callback.bot.get_me()
        payment = await platega.create_plan_payment(
            amount=plan.price,
            order_id=order_id,
            plan_title=plan.title,
            telegram_id=callback.from_user.id,
            payer_identifier=payer_identifier,
            return_url=f"https://t.me/{bot_user.username}",
        )
        await db.save_plan_order_payment(order_id, payment["id"], payment["url"])
    except PlategaError:
        await db.fail_plan_order(order_id)
        logging.exception("Platega payment creation failed for plan order %s", order_id)
        await callback.answer("Не удалось создать платёж. Попробуй ещё раз позже.", show_alert=True)
        return

    await edit_callback_screen(callback,
        f"🧾 <b>Сводка заказа №{order_id}</b>\n\n"
        f"Тариф: <b>{html.escape(plan.title)}</b>\n"
        f"Срок: <b>{plan.days} дней</b>\n"
        f"К оплате: <b>{plan.price} ₽</b>\n\n"
        "Вы покупаете доступ к VPN-подписке на указанный срок. Срок начнётся после подтверждения оплаты; "
        "если подписка ещё активна, новые дни добавятся к её окончанию.\n\n"
        f"{links}\n\n"
        "Нажимая «Оплатить», вы соглашаетесь с Пользовательским соглашением и подтверждаете "
        "ознакомление с Политикой конфиденциальности.",
        reply_markup=plan_payment_menu(payment["url"], order_id, plan.price), parse_mode="HTML")
    await callback.answer()


async def activate_plan(callback: CallbackQuery, plan, *, order_id: int | None = None) -> bool:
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
        if order_id is not None:
            await db.complete_plan_order(
                order_id, callback.from_user.id, plan.code, starts_at, expires_at,
                credentials["client_id"], credentials["subscription_url"])
        else:
            await db.record_subscription(callback.from_user.id, plan.code, starts_at, expires_at,
                                         credentials["client_id"], credentials["subscription_url"])
    except (PanelNotConfigured, PanelError, httpx.HTTPError, ValueError) as exc:
        logging.exception("Plan purchase provisioning failed for %s", callback.from_user.id)
        if order_id is not None:
            await db.release_plan_order(order_id, callback.from_user.id)
        if isinstance(exc, PanelError):
            detail = str(exc)
        elif isinstance(exc, httpx.HTTPStatusError):
            detail = f"3x-ui вернула HTTP {exc.response.status_code}"
        else:
            detail = f"ошибка соединения с 3x-ui ({type(exc).__name__})"
        await callback.answer(
            f"Не удалось выдать VPN. Списание отменено. Причина: {detail[:180]}",
            show_alert=True)
        return False
    await edit_callback_screen(callback,
        f"✅ Тариф «{plan.title}» активирован до {format_expiry(expires_at.isoformat())}.\n\n"
        "Открой раздел «Мой VPN», чтобы посмотреть срок и получить ссылку.", reply_markup=connection_menu())
    await callback.answer("Тариф куплен")
    return True


@dp.callback_query(F.data.startswith("payment_check:"))
async def check_plan_payment(callback: CallbackQuery):
    try:
        order_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return await callback.answer("Заказ не найден.", show_alert=True)
    order = await db.get_plan_order(order_id, callback.from_user.id)
    if not order or not order["transaction_id"]:
        return await callback.answer("Платёж не найден.", show_alert=True)
    if order["status"] == "succeeded":
        return await callback.answer("Тариф уже активирован.", show_alert=True)
    if order["status"] != "pending":
        return await callback.answer("Заказ сейчас обрабатывается или закрыт.", show_alert=True)
    if not platega.configured:
        return await callback.answer("Касса не настроена.")
    try:
        transaction = await platega.get_transaction(order["transaction_id"])
        if (str(transaction.get("id")) != order["transaction_id"]
                or platega.confirmed_amount(transaction) != order["amount"]
                or transaction.get("payload") != f"sexvpn-plan-order:{order_id}"):
            raise PlategaError("Параметры оплаты не совпали с заказом.")
        status = str(transaction.get("status", "")).upper()
        if status == "CANCELED":
            await db.cancel_plan_order(order_id, callback.from_user.id)
            return await callback.answer("Платёж отменён.", show_alert=True)
        if status != "CONFIRMED":
            return await callback.answer("Платёж ещё не подтверждён.", show_alert=True)
    except PlategaError:
        logging.exception("Platega payment verification failed for plan order %s", order_id)
        return await callback.answer("Не удалось подтвердить платёж. Попробуй позже.", show_alert=True)

    if not await db.claim_plan_order(order_id, callback.from_user.id):
        return await callback.answer("Платёж уже обрабатывается.", show_alert=True)
    plan = get_plan(order["plan_code"])
    if not plan:
        await db.release_plan_order(order_id, callback.from_user.id)
        return await callback.answer("Тариф заказа не найден. Обратись в поддержку.", show_alert=True)
    await activate_plan(callback, plan, order_id=order_id)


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
        BotCommand(command="delete_subscriptions", description="Удалить все подписки пользователя"),
        BotCommand(command="gift3", description="Подарить всем 3 дня VPN"),
        BotCommand(command="users", description="Список зарегистрированных пользователей"),
        BotCommand(command="stats", description="Статистика бота"),
        BotCommand(command="myid", description="Показать Telegram ID"),
        BotCommand(command="broadcast", description="Рассылка сообщения всем пользователям"),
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
    expiration_task = None
    referral_task = None
    try:
        await register_commands(bot)
        expiration_task = asyncio.create_task(notify_expired_subscriptions(bot))
        referral_task = asyncio.create_task(retry_pending_referral_rewards(bot))
        await dp.start_polling(bot)
    finally:
        if expiration_task:
            expiration_task.cancel()
            await asyncio.gather(expiration_task, return_exceptions=True)
        if referral_task:
            referral_task.cancel()
            await asyncio.gather(referral_task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
