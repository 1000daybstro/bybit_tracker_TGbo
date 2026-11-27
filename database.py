from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "tracker.db"
DEFAULT_WATCHLIST_SYMBOL = "SOLUSDT"
VALID_ALERT_DIRECTIONS = frozenset({"above", "below"})


class Database:
    """Async SQLite storage for users, watchlists, and price alerts."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA foreign_keys = ON;")
            yield conn
        finally:
            await conn.close()

    async def init_db(self) -> None:
        """Create database tables and indexes if they do not already exist."""
        async with self._connect() as conn:
            await conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS watchlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (user_id, symbol),
                    FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS price_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    target_price REAL NOT NULL,
                    direction TEXT NOT NULL CHECK (direction IN ('above', 'below')),
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    triggered_at TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_watchlists_user_id
                    ON watchlists (user_id);

                CREATE INDEX IF NOT EXISTS idx_price_alerts_user_active
                    ON price_alerts (user_id, is_active);

                CREATE TABLE IF NOT EXISTS seen_solana_tokens (
                    token_address TEXT PRIMARY KEY,
                    symbol TEXT,
                    name TEXT,
                    dex_url TEXT,
                    price_usd REAL,
                    liquidity_usd REAL,
                    volume_1h REAL,
                    fdv REAL,
                    pair_created_at INTEGER,
                    dex_id TEXT,
                    first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS solana_alert_settings (
                    user_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    min_liquidity_usd REAL NOT NULL DEFAULT 5000.0,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id) ON DELETE CASCADE
                );
                """
            )
            await conn.commit()

    async def ensure_user(self, user_id: int) -> bool:
        """Ensure a user record exists and has the default SOLUSDT coin if newly created.

        Unlike `add_user`, this does not overwrite existing username/first_name metadata.
        """
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                INSERT OR IGNORE INTO users (user_id)
                VALUES (?)
                """,
                (user_id,),
            )
            is_new = cursor.rowcount > 0

            if is_new:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO watchlists (user_id, symbol)
                    VALUES (?, ?)
                    """,
                    (user_id, DEFAULT_WATCHLIST_SYMBOL),
                )

            await conn.commit()
            return is_new

    async def add_user(
        self,
        user_id: int,
        username: str | None = None,
        first_name: str | None = None,
    ) -> bool:
        """Register a user (or update profile fields) and add SOLUSDT on first signup.

        Returns True if the user was newly created, False if they already existed.
        """
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                INSERT OR IGNORE INTO users (user_id, username, first_name)
                VALUES (?, ?, ?)
                """,
                (user_id, username, first_name),
            )
            is_new = cursor.rowcount > 0

            if is_new:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO watchlists (user_id, symbol)
                    VALUES (?, ?)
                    """,
                    (user_id, DEFAULT_WATCHLIST_SYMBOL),
                )
            else:
                await conn.execute(
                    """
                    UPDATE users
                    SET username = ?, first_name = ?
                    WHERE user_id = ?
                    """,
                    (username, first_name, user_id),
                )

            await conn.commit()
            return is_new

    async def get_watchlist(self, user_id: int) -> list[str]:
        """Return the list of tracked ticker symbols for a user."""
        async with self._connect() as conn:
            async with conn.execute(
                """
                SELECT symbol
                FROM watchlists
                WHERE user_id = ?
                ORDER BY id ASC
                """,
                (user_id,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [str(row["symbol"]) for row in rows]

    async def add_to_watchlist(self, user_id: int, symbol: str) -> bool:
        """Add a ticker symbol to a user's watchlist. Returns True if newly added."""
        normalized = symbol.strip().upper()
        if not normalized:
            raise ValueError("Symbol must not be empty.")

        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                INSERT OR IGNORE INTO watchlists (user_id, symbol)
                VALUES (?, ?)
                """,
                (user_id, normalized),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def remove_from_watchlist(self, user_id: int, symbol: str) -> bool:
        """Remove a ticker symbol from a user's watchlist. Returns True if removed."""
        normalized = symbol.strip().upper()
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                DELETE FROM watchlists
                WHERE user_id = ? AND symbol = ?
                """,
                (user_id, normalized),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def create_alert(
        self,
        user_id: int,
        symbol: str,
        target_price: float,
        direction: str,
    ) -> int:
        """Create a price alert and return its ID."""
        normalized_symbol = symbol.strip().upper()
        normalized_direction = direction.strip().lower()
        if not normalized_symbol:
            raise ValueError("Symbol must not be empty.")
        if target_price <= 0:
            raise ValueError("Target price must be positive.")
        if normalized_direction not in VALID_ALERT_DIRECTIONS:
            raise ValueError("Direction must be 'above' or 'below'.")

        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO price_alerts (user_id, symbol, target_price, direction)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, normalized_symbol, target_price, normalized_direction),
            )
            await conn.commit()
            if cursor.lastrowid is None:
                raise RuntimeError("Failed to retrieve inserted alert ID.")
            return int(cursor.lastrowid)

    async def get_alerts(
        self,
        user_id: int | None = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Fetch price alerts, optionally filtered by user_id and active state."""
        conditions: list[str] = []
        params: list[Any] = []

        if user_id is not None:
            conditions.append("user_id = ?")
            params.append(user_id)
        if active_only:
            conditions.append("is_active = 1")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""
            SELECT id, user_id, symbol, target_price, direction, is_active, created_at, triggered_at
            FROM price_alerts
            {where_clause}
            ORDER BY id ASC
        """

        async with self._connect() as conn:
            async with conn.execute(query, params) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def deactivate_alert(self, alert_id: int) -> bool:
        """Mark an alert as triggered/inactive. Returns True if updated."""
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                UPDATE price_alerts
                SET is_active = 0, triggered_at = CURRENT_TIMESTAMP
                WHERE id = ? AND is_active = 1
                """,
                (alert_id,),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def delete_alert(self, alert_id: int, user_id: int) -> bool:
        """Delete a user's alert by ID. Returns True if deleted."""
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                DELETE FROM price_alerts
                WHERE id = ? AND user_id = ?
                """,
                (alert_id, user_id),
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def get_solana_settings(self, user_id: int) -> dict[str, Any]:
        """Return a user's Solana listing notification settings."""
        await self.ensure_user(user_id)
        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO solana_alert_settings (user_id, enabled, min_liquidity_usd)
                VALUES (?, 0, 5000.0)
                """,
                (user_id,),
            )
            await conn.commit()
            async with conn.execute(
                """
                SELECT user_id, enabled, min_liquidity_usd, updated_at
                FROM solana_alert_settings
                WHERE user_id = ?
                """,
                (user_id,),
            ) as cursor:
                row = await cursor.fetchone()
                if row is None:
                    return {
                        "user_id": user_id,
                        "enabled": False,
                        "min_liquidity_usd": 5000.0,
                    }
                return {
                    "user_id": int(row["user_id"]),
                    "enabled": bool(row["enabled"]),
                    "min_liquidity_usd": float(row["min_liquidity_usd"]),
                }

    async def update_solana_settings(
        self,
        user_id: int,
        enabled: bool | None = None,
        min_liquidity_usd: float | None = None,
    ) -> dict[str, Any]:
        """Update a user's Solana listing notification toggle and minimum liquidity."""
        current = await self.get_solana_settings(user_id)
        next_enabled = current["enabled"] if enabled is None else bool(enabled)
        next_min_liq = (
            current["min_liquidity_usd"]
            if min_liquidity_usd is None
            else float(min_liquidity_usd)
        )
        if next_min_liq < 0:
            raise ValueError("min_liquidity_usd must be non-negative.")

        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO solana_alert_settings (user_id, enabled, min_liquidity_usd)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    min_liquidity_usd = excluded.min_liquidity_usd,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, 1 if next_enabled else 0, next_min_liq),
            )
            await conn.commit()

        return {
            "user_id": user_id,
            "enabled": next_enabled,
            "min_liquidity_usd": next_min_liq,
        }

    async def get_solana_subscribers(self) -> list[dict[str, Any]]:
        """Return all users who have enabled Solana new listing notifications."""
        async with self._connect() as conn:
            async with conn.execute(
                """
                SELECT user_id, min_liquidity_usd
                FROM solana_alert_settings
                WHERE enabled = 1
                """
            ) as cursor:
                rows = await cursor.fetchall()
                return [
                    {
                        "user_id": int(row["user_id"]),
                        "min_liquidity_usd": float(row["min_liquidity_usd"]),
                    }
                    for row in rows
                ]

    async def record_solana_listing_if_new(
        self,
        token_address: str,
        symbol: str,
        name: str,
        dex_url: str,
        price_usd: float | None = None,
        liquidity_usd: float | None = None,
        volume_1h: float | None = None,
        fdv: float | None = None,
        pair_created_at: int | None = None,
        dex_id: str | None = None,
    ) -> bool:
        """Persist a Solana token listing if unseen. Returns True only on first sighting."""
        async with self._connect() as conn:
            cursor = await conn.execute(
                """
                INSERT OR IGNORE INTO seen_solana_tokens (
                    token_address, symbol, name, dex_url,
                    price_usd, liquidity_usd, volume_1h, fdv, pair_created_at, dex_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    token_address,
                    symbol,
                    name,
                    dex_url,
                    price_usd,
                    liquidity_usd,
                    volume_1h,
                    fdv,
                    pair_created_at,
                    dex_id,
                ),
            )
            if cursor.rowcount == 0:
                await conn.execute(
                    """
                    UPDATE seen_solana_tokens
                    SET symbol = ?, name = ?, dex_url = ?,
                        price_usd = ?, liquidity_usd = ?, volume_1h = ?,
                        fdv = ?, pair_created_at = ?, dex_id = ?
                    WHERE token_address = ?
                    """,
                    (
                        symbol,
                        name,
                        dex_url,
                        price_usd,
                        liquidity_usd,
                        volume_1h,
                        fdv,
                        pair_created_at,
                        dex_id,
                        token_address,
                    ),
                )
            await conn.commit()
            return cursor.rowcount > 0

    async def get_recent_solana_listings(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return recently seen Solana token listings ordered newest first."""
        async with self._connect() as conn:
            async with conn.execute(
                """
                SELECT token_address, symbol, name, dex_url, price_usd,
                       liquidity_usd, volume_1h, fdv, pair_created_at, dex_id, first_seen_at
                FROM seen_solana_tokens
                ORDER BY first_seen_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]
