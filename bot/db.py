import os
from uuid import uuid4
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import aiosqlite


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: str):
        self.path = path

    @asynccontextmanager
    async def connect(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        try:
            yield db
        finally:
            await db.close()

    async def init(self):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT NOT NULL DEFAULT '',
                    balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
                    created_at TEXT NOT NULL,
                    last_message_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    plan_code TEXT NOT NULL,
                    starts_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    panel_client_id TEXT,
                    connection_uri TEXT
                );
                CREATE INDEX IF NOT EXISTS subscriptions_user_expiry
                    ON subscriptions(telegram_id, expires_at);
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    amount INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referrals (
                    referred_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                    referrer_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    rewarded_at TEXT
                );
                CREATE TABLE IF NOT EXISTS trials (
                    telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                    status TEXT NOT NULL DEFAULT 'pending',
                    granted_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referral_rewards (
                    referred_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                    expires_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
                CREATE TABLE IF NOT EXISTS topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    amount INTEGER NOT NULL CHECK(amount > 0),
                    status TEXT NOT NULL DEFAULT 'pending',
                    idempotence_key TEXT,
                    payment_id TEXT,
                    payment_url TEXT,
                    created_at TEXT NOT NULL
                );
            """)
            columns = {row[1] for row in await (await db.execute("PRAGMA table_info(referrals)")).fetchall()}
            user_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(users)")).fetchall()}
            if "last_message_id" not in user_columns:
                await db.execute("ALTER TABLE users ADD COLUMN last_message_id INTEGER")
            if "rewarded_at" not in columns:
                await db.execute("ALTER TABLE referrals ADD COLUMN rewarded_at TEXT")
            trial_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(trials)")).fetchall()}
            if "created_at" not in trial_columns:
                await db.execute("ALTER TABLE trials ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            reward_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(referral_rewards)")).fetchall()}
            if "status" not in reward_columns:
                await db.execute("ALTER TABLE referral_rewards ADD COLUMN status TEXT NOT NULL DEFAULT 'granted'")
            topup_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(topups)")).fetchall()}
            for name, declaration in (("idempotence_key", "TEXT"), ("payment_id", "TEXT"), ("payment_url", "TEXT")):
                if name not in topup_columns:
                    await db.execute(f"ALTER TABLE topups ADD COLUMN {name} {declaration}")

    async def upsert_user(self, user, referrer_id: int | None = None):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            existing = await (await db.execute("SELECT 1 FROM users WHERE telegram_id=?", (user.id,))).fetchone()
            await db.execute("""INSERT INTO users(telegram_id, username, first_name, created_at)
                VALUES(?, ?, ?, ?) ON CONFLICT(telegram_id) DO UPDATE SET
                username=excluded.username, first_name=excluded.first_name""",
                (user.id, user.username, user.first_name or "", now_iso()))
            if not existing and referrer_id and referrer_id != user.id:
                referrer = await (await db.execute("SELECT 1 FROM users WHERE telegram_id=?", (referrer_id,))).fetchone()
                if referrer:
                    await db.execute("INSERT OR IGNORE INTO referrals(referred_id,referrer_id) VALUES(?,?)",
                                     (user.id, referrer_id))
            if not existing:
                await db.execute("INSERT OR IGNORE INTO trials(telegram_id,status,created_at) VALUES(?,'pending',?)",
                                 (user.id, now_iso()))
            await db.commit()
            return not bool(existing)

    async def referral_stats(self, telegram_id: int) -> int:
        async with self.connect() as db:
            row = await (await db.execute("SELECT COUNT(*) n FROM referrals WHERE referrer_id=?", (telegram_id,))).fetchone()
            return row["n"]

    async def reward_referral(self, referred_id: int, amount: int) -> bool:
        """Credit the inviter once when a referred user first starts the bot."""
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT referrer_id FROM referrals WHERE referred_id=? AND rewarded_at IS NULL",
                (referred_id,))).fetchone()
            if not row:
                await db.rollback()
                return False
            referrer_id = row["referrer_id"]
            await db.execute("UPDATE users SET balance=balance+? WHERE telegram_id=?", (amount, referrer_id))
            await db.execute("INSERT INTO ledger(telegram_id,amount,reason,created_at) VALUES(?,?,?,?)",
                             (referrer_id, amount, f"referral:{referred_id}", now_iso()))
            await db.execute("UPDATE referrals SET rewarded_at=? WHERE referred_id=? AND rewarded_at IS NULL",
                             (now_iso(), referred_id))
            await db.commit()
            return True

    async def change_balance(self, telegram_id: int, amount: int, reason: str) -> int:
        """Atomically apply a signed balance change, refusing a negative balance."""
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT balance FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
            if not row or row["balance"] + amount < 0:
                await db.rollback()
                raise ValueError("Недостаточно средств")
            balance = row["balance"] + amount
            await db.execute("UPDATE users SET balance=? WHERE telegram_id=?", (balance, telegram_id))
            await db.execute("INSERT INTO ledger(telegram_id,amount,reason,created_at) VALUES(?,?,?,?)",
                             (telegram_id, amount, reason, now_iso()))
            await db.commit()
            return balance

    async def create_topup(self, telegram_id: int, amount: int) -> tuple[int, str]:
        idempotence_key = str(uuid4())
        async with self.connect() as db:
            cur = await db.execute("INSERT INTO topups(telegram_id,amount,idempotence_key,created_at) VALUES(?,?,?,?)",
                                   (telegram_id, amount, idempotence_key, now_iso()))
            await db.commit()
            return cur.lastrowid, idempotence_key

    async def save_topup_payment(self, order_id: int, payment_id: str, payment_url: str):
        async with self.connect() as db:
            await db.execute("UPDATE topups SET payment_id=?,payment_url=? WHERE id=? AND status='pending'",
                             (payment_id, payment_url, order_id))
            await db.commit()

    async def get_topup(self, order_id: int, telegram_id: int):
        async with self.connect() as db:
            cur = await db.execute("SELECT * FROM topups WHERE id=? AND telegram_id=?", (order_id, telegram_id))
            return await cur.fetchone()

    async def close_topup(self, order_id: int, status: str):
        if status not in {"canceled"}:
            raise ValueError("Invalid topup status")
        async with self.connect() as db:
            await db.execute("UPDATE topups SET status=? WHERE id=? AND status='pending'", (status, order_id))
            await db.commit()

    async def credit_topup(self, order_id: int, telegram_id: int, payment_id: str,
                           amount: int, currency: str) -> tuple[bool, int]:
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT * FROM topups WHERE id=? AND telegram_id=?",
                                          (order_id, telegram_id))).fetchone()
            if not row or row["payment_id"] != payment_id or row["amount"] != amount or currency != "RUB":
                await db.rollback()
                raise ValueError("Данные платежа не совпали с заявкой")
            user = await (await db.execute("SELECT balance FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
            if not user:
                await db.rollback()
                raise ValueError("Пользователь не найден")
            if row["status"] == "succeeded":
                await db.rollback()
                return False, user["balance"]
            if row["status"] != "pending":
                await db.rollback()
                raise ValueError("Заявка на пополнение уже закрыта")
            balance = user["balance"] + amount
            await db.execute("UPDATE users SET balance=? WHERE telegram_id=?", (balance, telegram_id))
            await db.execute("INSERT INTO ledger(telegram_id,amount,reason,created_at) VALUES(?,?,?,?)",
                             (telegram_id, amount, f"yookassa:{payment_id}", now_iso()))
            await db.execute("UPDATE topups SET status='succeeded' WHERE id=?", (order_id,))
            await db.commit()
            return True, balance

    async def add_trial_subscription(self, telegram_id: int, code: str, days: int,
                                     panel_client_id: str, connection_uri: str,
                                     grant_start: datetime | None = None) -> datetime:
        """Record a trial, optionally anchoring expiry to the initial signup time."""
        now = datetime.now(timezone.utc)
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            current = await (await db.execute("SELECT * FROM subscriptions WHERE telegram_id=? ORDER BY id DESC LIMIT 1",
                                               (telegram_id,))).fetchone()
            start = max(now, datetime.fromisoformat(current["expires_at"])) if current and current["status"] == "active" and datetime.fromisoformat(current["expires_at"]) > now else (grant_start or now)
            expiry = start + timedelta(days=days)
            if current:
                await db.execute("UPDATE subscriptions SET plan_code=?,starts_at=?,expires_at=?,status='active',panel_client_id=?,connection_uri=? WHERE id=?",
                                 (code, start.isoformat(), expiry.isoformat(), panel_client_id, connection_uri, current["id"]))
            else:
                await db.execute("INSERT INTO subscriptions(telegram_id,plan_code,starts_at,expires_at,status,panel_client_id,connection_uri) VALUES(?,?,?,?,?,?,?)",
                                 (telegram_id, code, start.isoformat(), expiry.isoformat(), "active", panel_client_id, connection_uri))
            await db.commit()
            return expiry

    async def pending_referral(self, referred_id: int):
        async with self.connect() as db:
            return await (await db.execute("SELECT referrer_id FROM referrals WHERE referred_id=? AND rewarded_at IS NULL", (referred_id,))).fetchone()

    async def mark_referral_rewarded(self, referred_id: int) -> bool:
        async with self.connect() as db:
            cur = await db.execute("UPDATE referrals SET rewarded_at=? WHERE referred_id=? AND rewarded_at IS NULL",
                                   (now_iso(), referred_id))
            await db.commit()
            return cur.rowcount == 1

    async def initial_trial_pending(self, telegram_id: int) -> bool:
        async with self.connect() as db:
            row = await (await db.execute("SELECT status FROM trials WHERE telegram_id=?", (telegram_id,))).fetchone()
            return bool(row and row["status"] == "pending")

    async def initial_trial_created_at(self, telegram_id: int) -> datetime | None:
        async with self.connect() as db:
            row = await (await db.execute("SELECT created_at FROM trials WHERE telegram_id=?", (telegram_id,))).fetchone()
            return datetime.fromisoformat(row["created_at"]) if row and row["created_at"] else None

    async def mark_initial_trial_granted(self, telegram_id: int):
        async with self.connect() as db:
            await db.execute("UPDATE trials SET status='granted',granted_at=? WHERE telegram_id=? AND status='pending'",
                             (now_iso(), telegram_id))
            await db.commit()

    async def ensure_trial_record(self, telegram_id: int):
        async with self.connect() as db:
            await db.execute("INSERT OR IGNORE INTO trials(telegram_id,status,created_at) VALUES(?,'pending',?)",
                             (telegram_id, now_iso()))
            await db.commit()

    async def record_referral_reward(self, referred_id: int, expires_at: datetime) -> bool:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute("INSERT OR IGNORE INTO referral_rewards(referred_id,expires_at,status) VALUES(?,?,'granted')",
                                   (referred_id, expires_at.isoformat()))
            if cur.rowcount:
                await db.execute("UPDATE referrals SET rewarded_at=? WHERE referred_id=? AND rewarded_at IS NULL",
                                 (now_iso(), referred_id))
            await db.commit()
            return cur.rowcount == 1

    async def queue_referral_reward(self, referred_id: int):
        async with self.connect() as db:
            await db.execute("INSERT OR IGNORE INTO referral_rewards(referred_id,expires_at,status) VALUES(?,?,'pending')",
                             (referred_id, now_iso()))
            await db.commit()

    async def referral_reward_referrer(self, referred_id: int) -> int | None:
        async with self.connect() as db:
            row = await (await db.execute("SELECT referrer_id FROM referrals WHERE referred_id=?", (referred_id,))).fetchone()
            return row["referrer_id"] if row else None

    async def referral_reward_pending(self, referred_id: int) -> bool:
        async with self.connect() as db:
            row = await (await db.execute("SELECT 1 FROM referral_rewards WHERE referred_id=? AND status='pending'",
                                          (referred_id,))).fetchone()
            return bool(row)

    async def complete_referral_reward(self, referred_id: int, expires_at: datetime) -> bool:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute("UPDATE referral_rewards SET expires_at=?,status='granted' WHERE referred_id=? AND status='pending'",
                                   (expires_at.isoformat(), referred_id))
            if cur.rowcount:
                await db.execute("UPDATE referrals SET rewarded_at=? WHERE referred_id=? AND rewarded_at IS NULL",
                                 (now_iso(), referred_id))
            await db.commit()
            return cur.rowcount == 1

    async def get_user(self, telegram_id: int):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            cur = await db.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
            return await cur.fetchone()

    async def last_message_id(self, telegram_id: int) -> int | None:
        async with self.connect() as db:
            row = await (await db.execute("SELECT last_message_id FROM users WHERE telegram_id=?",
                                          (telegram_id,))).fetchone()
            return row["last_message_id"] if row else None

    async def set_last_message_id(self, telegram_id: int, message_id: int):
        async with self.connect() as db:
            await db.execute("UPDATE users SET last_message_id=? WHERE telegram_id=?",
                             (message_id, telegram_id))
            await db.commit()

    async def add_balance(self, telegram_id: int, amount: int, reason: str) -> int:
        if amount <= 0:
            raise ValueError("Amount must be positive")
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            user = await (await db.execute("SELECT balance FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
            if user is None:
                raise ValueError("User has not started the bot")
            balance = user["balance"] + amount
            await db.execute("UPDATE users SET balance=? WHERE telegram_id=?", (balance, telegram_id))
            await db.execute("INSERT INTO ledger(telegram_id, amount, reason, created_at) VALUES(?,?,?,?)",
                             (telegram_id, amount, reason, now_iso()))
            await db.commit()
            return balance

    async def buy_plan(self, telegram_id: int, code: str, days: int, price: int) -> datetime | None:
        """Atomically debit balance and record the subscription after provider provisioning."""
        now = datetime.now(timezone.utc)
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            user = await (await db.execute("SELECT balance FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
            if user is None or user["balance"] < price:
                await db.rollback()
                return None
            previous = await (await db.execute("""SELECT expires_at FROM subscriptions
                WHERE telegram_id=? AND status='active' AND expires_at>? ORDER BY expires_at DESC LIMIT 1""",
                (telegram_id, now.isoformat()))).fetchone()
            start = max(now, datetime.fromisoformat(previous["expires_at"])) if previous else now
            expiry = start + timedelta(days=days)
            await db.execute("UPDATE users SET balance=balance-? WHERE telegram_id=?", (price, telegram_id))
            await db.execute("INSERT INTO subscriptions(telegram_id,plan_code,starts_at,expires_at,status) VALUES(?,?,?,?,?)",
                             (telegram_id, code, start.isoformat(), expiry.isoformat(), "active"))
            await db.execute("INSERT INTO ledger(telegram_id,amount,reason,created_at) VALUES(?,?,?,?)",
                             (telegram_id, -price, f"purchase:{code}", now.isoformat()))
            await db.commit()
            return expiry

    async def next_subscription_period(self, telegram_id: int, days: int) -> tuple[datetime, datetime]:
        now = datetime.now(timezone.utc)
        async with self.connect() as db:
            previous = await (await db.execute("""SELECT expires_at FROM subscriptions
                WHERE telegram_id=? AND status='active' AND expires_at>? ORDER BY expires_at DESC LIMIT 1""",
                (telegram_id, now.isoformat()))).fetchone()
        start = max(now, datetime.fromisoformat(previous["expires_at"])) if previous else now
        return start, start + timedelta(days=days)

    async def record_subscription(self, telegram_id: int, plan_code: str, starts_at: datetime,
                                  expires_at: datetime, panel_client_id: str, connection_uri: str):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            current = await (await db.execute(
                "SELECT id FROM subscriptions WHERE telegram_id=? ORDER BY id DESC LIMIT 1", (telegram_id,)
            )).fetchone()
            values = (plan_code, starts_at.isoformat(), expires_at.isoformat(), "active",
                      panel_client_id, connection_uri)
            if current:
                await db.execute("""UPDATE subscriptions SET plan_code=?, starts_at=?, expires_at=?, status=?,
                    panel_client_id=?, connection_uri=? WHERE id=?""", (*values, current["id"]))
            else:
                await db.execute("""INSERT INTO subscriptions
                    (telegram_id,plan_code,starts_at,expires_at,status,panel_client_id,connection_uri)
                    VALUES(?,?,?,?,?,?,?)""",
                    (telegram_id, *values))
            await db.commit()

    async def latest_subscription(self, telegram_id: int):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            cur = await db.execute("SELECT * FROM subscriptions WHERE telegram_id=? ORDER BY id DESC LIMIT 1", (telegram_id,))
            return await cur.fetchone()

    async def revoke_latest_subscription(self, telegram_id: int) -> bool:
        async with self.connect() as db:
            cur = await db.execute(
                "UPDATE subscriptions SET status='revoked' WHERE id=("
                "SELECT id FROM subscriptions WHERE telegram_id=? ORDER BY id DESC LIMIT 1) "
                "AND status!='revoked'",
                (telegram_id,))
            await db.commit()
            return cur.rowcount == 1

    async def stats(self):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            users = await (await db.execute("SELECT COUNT(*) n FROM users")).fetchone()
            active = await (await db.execute("SELECT COUNT(*) n FROM subscriptions WHERE status='active' AND expires_at>?", (now_iso(),))).fetchone()
            return users["n"], active["n"]
