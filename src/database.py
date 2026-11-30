import sqlite3
from datetime import datetime
from src.config import DB_PATH, INITIAL_BANKROLL

class BetTrackerDB:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_tables()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def get_pending_bets(self) -> list[dict]:
            with self._connect() as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT * FROM bets WHERE status = 'PENDING'"
                ).fetchall()
                return [dict(r) for r in rows]

    def _init_tables(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    game_date TEXT NOT NULL,
                    game_id TEXT NOT NULL,
                    matchup TEXT NOT NULL,
                    market_type TEXT NOT NULL,     -- 'TOTAL', 'PLAYER_PTS', 'PLAYER_REB', 'MONEYLINE'
                    selection TEXT NOT NULL,       -- Ej: 'OVER 224.5' o 'Luka Doncic OVER 31.5 PTS'
                    odds REAL NOT NULL,
                    model_prob REAL NOT NULL,
                    edge REAL NOT NULL,
                    stake_amount REAL NOT NULL,
                    status TEXT DEFAULT 'PENDING', -- 'PENDING', 'WON', 'LOST', 'PUSH'
                    actual_value REAL,
                    profit REAL DEFAULT 0.0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bankroll_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    balance REAL NOT NULL,
                    total_invested REAL NOT NULL,
                    net_profit REAL NOT NULL,
                    roi_pct REAL NOT NULL,
                    win_rate_pct REAL NOT NULL
                )
            """)

    def get_current_bankroll(self) -> float:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT balance FROM bankroll_log ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return row[0] if row else INITIAL_BANKROLL

    def save_pick(self, pick: dict):
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO bets (
                    created_at, game_date, game_id, matchup, market_type,
                    selection, odds, model_prob, edge, stake_amount
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                datetime.utcnow().isoformat(),
                pick["game_date"],
                pick["game_id"],
                pick["matchup"],
                pick["market_type"],
                pick["selection"],
                pick["odds"],
                pick["model_prob"],
                pick["edge"],
                pick["stake_amount"],
            ))

    def settle_bet(self, bet_id: int, status: str, actual_value: float):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT odds, stake_amount FROM bets WHERE id = ? AND status = 'PENDING'",
                (bet_id,)
            ).fetchone()
            if not row:
                return
            odds, stake = row
            if status == "WON":
                profit = round(stake * (odds - 1.0), 2)
            elif status == "LOST":
                profit = round(-stake, 2)
            else:  # PUSH (reembolso)
                profit = 0.0

            conn.execute("""
                UPDATE bets
                SET status = ?, actual_value = ?, profit = ?
                WHERE id = ?
            """, (status, actual_value, profit, bet_id))

    def get_performance_summary(self) -> dict:
        with self._connect() as conn:
            settled = conn.execute("""
                SELECT
                    COUNT(*) as total,
                    SUM(CASE WHEN status = 'WON' THEN 1 ELSE 0 END) as wins,
                    SUM(CASE WHEN status = 'LOST' THEN 1 ELSE 0 END) as losses,
                    COALESCE(SUM(stake_amount), 0.0) as invested,
                    COALESCE(SUM(profit), 0.0) as net_profit
                FROM bets
                WHERE status IN ('WON', 'LOST', 'PUSH')
            """).fetchone()

            total, wins, losses, invested, net_profit = settled
            decided = (wins or 0) + (losses or 0)
            win_rate = ((wins / decided) * 100.0) if decided > 0 else 0.0
            roi = ((net_profit / invested) * 100.0) if invested > 0 else 0.0
            balance = round(INITIAL_BANKROLL + net_profit, 2)

            conn.execute("""
                INSERT INTO bankroll_log (
                    recorded_at, balance, total_invested, net_profit, roi_pct, win_rate_pct
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (datetime.utcnow().isoformat(), balance, invested, net_profit, roi, win_rate))

            return {
                "balance": balance,
                "total_bets": total or 0,
                "wins": wins or 0,
                "losses": losses or 0,
                "win_rate_pct": round(win_rate, 2),
                "invested": round(invested, 2),
                "net_profit": round(net_profit, 2),
                "roi_pct": round(roi, 2),
            }