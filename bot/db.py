import os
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
                    expiration_notified_at TEXT,
                    panel_client_id TEXT,
                    connection_uri TEXT
                );
                CREATE INDEX IF NOT EXISTS subscriptions_user_expiry
                    ON subscriptions(telegram_id, expires_at);
                CREATE TABLE IF NOT EXISTS referrals (
                    referred_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                    referrer_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    rewarded_at TEXT,
                    reward_status TEXT NOT NULL DEFAULT 'pending',
                    reward_claimed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS trials (
                    telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                    status TEXT NOT NULL DEFAULT 'pending',
                    granted_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plan_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
                    plan_code TEXT NOT NULL,
                    amount INTEGER NOT NULL CHECK(amount > 0 AND amount <= 10000),
                    payer_identifier TEXT NOT NULL,
                    transaction_id TEXT UNIQUE,
                    payment_url TEXT,
                    status TEXT NOT NULL DEFAULT 'creating',
                    created_at TEXT NOT NULL
                );
            """)
            columns = {row[1] for row in await (await db.execute("PRAGMA table_info(referrals)")).fetchall()}
            user_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(users)")).fetchall()}
            if "last_message_id" not in user_columns:
                await db.execute("ALTER TABLE users ADD COLUMN last_message_id INTEGER")
            if "checkout_email" in user_columns:
                await db.execute("ALTER TABLE users DROP COLUMN checkout_email")
            if "rewarded_at" not in columns:
                await db.execute("ALTER TABLE referrals ADD COLUMN rewarded_at TEXT")
            if "reward_status" not in columns:
                await db.execute("ALTER TABLE referrals ADD COLUMN reward_status TEXT NOT NULL DEFAULT 'pending'")
                await db.execute("UPDATE referrals SET reward_status='granted' WHERE rewarded_at IS NOT NULL")
            if "reward_claimed_at" not in columns:
                await db.execute("ALTER TABLE referrals ADD COLUMN reward_claimed_at TEXT")
                await db.execute("UPDATE referrals SET reward_status='pending' WHERE reward_status='processing'")
            user_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(users)")).fetchall()}
            if "balance" in user_columns:
                await db.execute("ALTER TABLE users DROP COLUMN balance")
            await db.execute("DROP TABLE IF EXISTS ledger")
            await db.execute("DROP TABLE IF EXISTS referral_rewards")
            order_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(plan_orders)")).fetchall()}
            if "email" in order_columns and "payer_identifier" not in order_columns:
                await db.execute("ALTER TABLE plan_orders RENAME COLUMN email TO payer_identifier")
            trial_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(trials)")).fetchall()}
            if "created_at" not in trial_columns:
                await db.execute("ALTER TABLE trials ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            await db.execute("DROP TABLE IF EXISTS topups")
            subscription_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(subscriptions)")).fetchall()}
            if "expiration_notified_at" not in subscription_columns:
                await db.execute("ALTER TABLE subscriptions ADD COLUMN expiration_notified_at TEXT")
            await db.commit()

    async def create_plan_order(self, telegram_id: int, plan_code: str, amount: int,
                                payer_identifier: str) -> int:
        from .plans import MAX_TRANSACTION_AMOUNT, get_plan

        plan = get_plan(plan_code)
        if not plan or amount != plan.price or amount < 1 or amount > MAX_TRANSACTION_AMOUNT:
            raise ValueError("Заказ не соответствует выбранному тарифу")
        async with self.connect() as db:
            cur = await db.execute(
                "INSERT INTO plan_orders(telegram_id,plan_code,amount,payer_identifier,status,created_at) VALUES(?,?,?,?, 'creating', ?)",
                (telegram_id, plan_code, amount, payer_identifier, now_iso()))
            await db.commit()
            return cur.lastrowid

    async def save_plan_order_payment(self, order_id: int, transaction_id: str, payment_url: str):
        async with self.connect() as db:
            await db.execute(
                "UPDATE plan_orders SET transaction_id=?,payment_url=?,status='pending' WHERE id=? AND status='creating'",
                (transaction_id, payment_url, order_id))
            await db.commit()

    async def fail_plan_order(self, order_id: int):
        async with self.connect() as db:
            await db.execute("UPDATE plan_orders SET status='failed' WHERE id=? AND status='creating'", (order_id,))
            await db.commit()

    async def get_plan_order(self, order_id: int, telegram_id: int):
        async with self.connect() as db:
            row = await (await db.execute(
                "SELECT * FROM plan_orders WHERE id=? AND telegram_id=?", (order_id, telegram_id))).fetchone()
            return row

    async def claim_plan_order(self, order_id: int, telegram_id: int) -> bool:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                "UPDATE plan_orders SET status='provisioning' WHERE id=? AND telegram_id=? AND status='pending'",
                (order_id, telegram_id))
            await db.commit()
            return cur.rowcount == 1

    async def complete_plan_order(self, order_id: int, telegram_id: int, plan_code: str,
                                  starts_at: datetime, expires_at: datetime,
                                  panel_client_id: str, connection_uri: str):
        async with self.connect() as db:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("BEGIN IMMEDIATE")
            order = await (await db.execute(
                "SELECT status,plan_code FROM plan_orders WHERE id=? AND telegram_id=?",
                (order_id, telegram_id))).fetchone()
            if not order or order["status"] != "provisioning" or order["plan_code"] != plan_code:
                await db.rollback()
                raise ValueError("Заказ больше не ожидает активации")
            current = await (await db.execute(
                "SELECT id FROM subscriptions WHERE telegram_id=? ORDER BY id DESC LIMIT 1",
                (telegram_id,))).fetchone()
            values = (plan_code, starts_at.isoformat(), expires_at.isoformat(), "active",
                      panel_client_id, connection_uri)
            if current:
                await db.execute(
                    "UPDATE subscriptions SET plan_code=?,starts_at=?,expires_at=?,status=?,panel_client_id=?,connection_uri=?,expiration_notified_at=NULL WHERE id=?",
                    (*values, current["id"]))
            else:
                await db.execute(
                    "INSERT INTO subscriptions(telegram_id,plan_code,starts_at,expires_at,status,panel_client_id,connection_uri) VALUES(?,?,?,?,?,?,?)",
                    (telegram_id, *values))
            await db.execute("UPDATE plan_orders SET status='succeeded' WHERE id=?", (order_id,))
            await db.commit()

    async def release_plan_order(self, order_id: int, telegram_id: int):
        async with self.connect() as db:
            await db.execute(
                "UPDATE plan_orders SET status='pending' WHERE id=? AND telegram_id=? AND status='provisioning'",
                (order_id, telegram_id))
            await db.commit()

    async def cancel_plan_order(self, order_id: int, telegram_id: int):
        async with self.connect() as db:
            await db.execute(
                "UPDATE plan_orders SET status='canceled' WHERE id=? AND telegram_id=? AND status='pending'",
                (order_id, telegram_id))
            await db.commit()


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

    async def pending_referral_inviter(self, referred_id: int) -> int | None:
        async with self.connect() as db:
            row = await (await db.execute(
                "SELECT referrer_id FROM referrals WHERE referred_id=? AND reward_status='pending'",
                (referred_id,))).fetchone()
            return row["referrer_id"] if row else None

    async def pending_referrals_for(self, referrer_id: int) -> list[int]:
        async with self.connect() as db:
            rows = await (await db.execute(
                "SELECT referred_id FROM referrals WHERE referrer_id=? AND reward_status='pending' ORDER BY referred_id",
                (referrer_id,))).fetchall()
            return [row["referred_id"] for row in rows]

    async def pending_referral_pairs(self) -> list[tuple[int, int]]:
        async with self.connect() as db:
            rows = await (await db.execute(
                "SELECT referred_id,referrer_id FROM referrals WHERE reward_status='pending' ORDER BY referred_id"
            )).fetchall()
            return [(row["referred_id"], row["referrer_id"]) for row in rows]

    async def reset_stale_referral_rewards(self, stale_minutes: int = 5):
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)).isoformat()
        async with self.connect() as db:
            cur = await db.execute(
                "UPDATE referrals SET reward_status='pending',reward_claimed_at=NULL "
                "WHERE reward_status='processing' AND (reward_claimed_at IS NULL OR reward_claimed_at<?)",
                (cutoff,))
            await db.commit()
            return cur.rowcount

    async def claim_referral_reward(self, referred_id: int, referrer_id: int) -> bool:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                "UPDATE referrals SET reward_status='processing',reward_claimed_at=? "
                "WHERE referred_id=? AND referrer_id=? AND reward_status='pending'",
                (now_iso(), referred_id, referrer_id))
            await db.commit()
            return cur.rowcount == 1

    async def complete_referral_reward(self, referred_id: int, referrer_id: int) -> bool:
        async with self.connect() as db:
            cur = await db.execute(
                "UPDATE referrals SET reward_status='granted',rewarded_at=?,reward_claimed_at=NULL "
                "WHERE referred_id=? AND referrer_id=? AND reward_status='processing'",
                (now_iso(), referred_id, referrer_id))
            await db.commit()
            return cur.rowcount == 1

    async def release_referral_reward(self, referred_id: int, referrer_id: int):
        async with self.connect() as db:
            await db.execute(
                "UPDATE referrals SET reward_status='pending',reward_claimed_at=NULL "
                "WHERE referred_id=? AND referrer_id=? AND reward_status='processing'",
                (referred_id, referrer_id))
            await db.commit()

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
                await db.execute("UPDATE subscriptions SET plan_code=?,starts_at=?,expires_at=?,status='active',panel_client_id=?,connection_uri=?,expiration_notified_at=NULL WHERE id=?",
                                 (code, start.isoformat(), expiry.isoformat(), panel_client_id, connection_uri, current["id"]))
            else:
                await db.execute("INSERT INTO subscriptions(telegram_id,plan_code,starts_at,expires_at,status,panel_client_id,connection_uri) VALUES(?,?,?,?,?,?,?)",
                                 (telegram_id, code, start.isoformat(), expiry.isoformat(), "active", panel_client_id, connection_uri))
            await db.commit()
            return expiry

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
                    panel_client_id=?, connection_uri=?, expiration_notified_at=NULL WHERE id=?""", (*values, current["id"]))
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

    async def update_subscription_url(self, subscription_id: int, connection_uri: str):
        async with self.connect() as db:
            await db.execute("UPDATE subscriptions SET connection_uri=? WHERE id=?",
                             (connection_uri, subscription_id))
            await db.commit()

    async def subscriptions_for(self, telegram_id: int) -> list:
        async with self.connect() as db:
            rows = await (await db.execute(
                "SELECT * FROM subscriptions WHERE telegram_id=? ORDER BY id",
                (telegram_id,))).fetchall()
            return rows

    async def delete_all_subscriptions(self, telegram_id: int) -> int:
        async with self.connect() as db:
            cur = await db.execute("DELETE FROM subscriptions WHERE telegram_id=?", (telegram_id,))
            await db.commit()
            return cur.rowcount

    async def users_page(self, limit: int, offset: int) -> tuple[int, list]:
        async with self.connect() as db:
            count = await (await db.execute("SELECT COUNT(*) AS n FROM users")).fetchone()
            rows = await (await db.execute(
                "SELECT telegram_id,username,first_name,created_at FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset))).fetchall()
            return count["n"], rows

    async def all_user_ids(self) -> list[int]:
        async with self.connect() as db:
            rows = await (await db.execute("SELECT telegram_id FROM users ORDER BY telegram_id")).fetchall()
            return [row["telegram_id"] for row in rows]

    async def pending_expired_subscriptions(self) -> list:
        async with self.connect() as db:
            rows = await (await db.execute("""
                SELECT s.id, s.telegram_id FROM subscriptions s
                WHERE s.status='active' AND s.expires_at<=? AND s.expiration_notified_at IS NULL
                  AND s.id=(SELECT MAX(s2.id) FROM subscriptions s2 WHERE s2.telegram_id=s.telegram_id)
            """, (now_iso(),))).fetchall()
            return rows

    async def mark_expiration_notified(self, subscription_id: int):
        async with self.connect() as db:
            await db.execute(
                "UPDATE subscriptions SET expiration_notified_at=? WHERE id=? AND expiration_notified_at IS NULL",
                (now_iso(), subscription_id))
            await db.commit()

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
