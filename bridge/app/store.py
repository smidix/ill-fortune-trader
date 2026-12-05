"""Local SQLite store for rule state. This is the source of truth for the daily lock,
so the rules keep working even if Supabase or the frontend is down."""
from __future__ import annotations

import json
import sqlite3
import uuid
import threading
import time
from typing import Dict, List, Optional


def _upgrade(cfg: Dict) -> Dict:
    """Saved strategies get fields added in later releases (with defaults) - see strategy.upgrade."""
    from .strategy import upgrade  # local import: strategy imports news, which is fine, but keep store light
    return upgrade(cfg)

SCHEMA = """
CREATE TABLE IF NOT EXISTS day_state (
    login INTEGER NOT NULL,
    day TEXT NOT NULL,
    start_equity REAL NOT NULL,
    locked INTEGER NOT NULL DEFAULT 0,
    lock_reason TEXT,
    locked_at INTEGER,
    target_reached_at INTEGER,
    min_pnl REAL NOT NULL DEFAULT 0,
    max_pnl REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (login, day)
);
CREATE TABLE IF NOT EXISTS rule_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    login INTEGER NOT NULL DEFAULT 0,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,      -- reject | lock | target | order | modify | close
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    payload TEXT
);
CREATE INDEX IF NOT EXISTS rule_events_ts ON rule_events(ts);
CREATE TABLE IF NOT EXISTS accounts (
    login INTEGER PRIMARY KEY,
    server TEXT NOT NULL,
    label TEXT,
    password_enc BLOB,        -- DPAPI-encrypted on Windows; NULL = use the password MT5 has saved
    added_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL       -- JSON
);
CREATE TABLE IF NOT EXISTS ai_conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    session_id TEXT,          -- the CLI's own session/thread id, for resume
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES ai_conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,       -- user | assistant
    parts TEXT NOT NULL,      -- JSON list of {type: text|tool, ...}
    error TEXT,
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_messages_conv ON ai_messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS strategies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    config TEXT NOT NULL,     -- JSON, see strategy.normalize
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL,
    login INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    runner TEXT,              -- process currently running it (lease)
    runner_role TEXT,         -- main | agent
    lease_until REAL,
    heartbeat REAL,
    last_bar INTEGER,         -- last closed bar evaluated (so a restart never trades the same bar twice)
    last_error TEXT,
    snapshot TEXT,            -- JSON: account/positions as the runner last saw them
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,       -- signal | skip | ai | order | close | error | info
    message TEXT NOT NULL,
    payload TEXT
);
CREATE INDEX IF NOT EXISTS agent_events_agent ON agent_events(agent_id, id);
CREATE TABLE IF NOT EXISTS trades (
    login INTEGER NOT NULL,
    position_id INTEGER NOT NULL,
    demo INTEGER NOT NULL,
    agent_id INTEGER,
    data TEXT NOT NULL,            -- the trade as group_trades() returns it
    close_time INTEGER NOT NULL,
    PRIMARY KEY (login, position_id)
);
CREATE INDEX IF NOT EXISTS trades_close ON trades(close_time);
CREATE TABLE IF NOT EXISTS screen_time (   -- seconds the owner had the app open and in use, per day and tab
    day TEXT NOT NULL,            -- YYYY-MM-DD in the trading time zone
    section TEXT NOT NULL,        -- trading | journal | ai | agents | settings
    seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, section)
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,           -- chat | agent | realtime | transcribe
    provider TEXT NOT NULL,       -- claude | codex | openai
    model TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0  -- realtime: billed; claude: API-equivalent value (the plan pays)
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
CREATE TABLE IF NOT EXISTS push_subs (
    endpoint TEXT PRIMARY KEY,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    label TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tp_plans (
    ticket INTEGER PRIMARY KEY,   -- position (or the pending order that becomes it)
    login INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    breakeven INTEGER NOT NULL DEFAULT 0,  -- move SL to entry after TP1
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tp_levels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket INTEGER NOT NULL,
    idx INTEGER NOT NULL,         -- 1 = TP1 ...
    price REAL NOT NULL,
    volume REAL NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    done_at INTEGER
);
CREATE INDEX IF NOT EXISTS tp_levels_ticket ON tp_levels(ticket, idx);
CREATE TABLE IF NOT EXISTS news (
    ts INTEGER NOT NULL,          -- UTC seconds
    currency TEXT NOT NULL,       -- USD, EUR, ...
    impact TEXT NOT NULL,         -- high | medium | low | holiday
    title TEXT NOT NULL,
    forecast TEXT,
    previous TEXT,
    source TEXT NOT NULL,         -- ff (live feed) | csv (imported history)
    PRIMARY KEY (ts, currency, title)
);
CREATE INDEX IF NOT EXISTS news_ts ON news(ts);
CREATE TABLE IF NOT EXISTS price_alerts (  -- the owner's price alarms: a push when the bid reaches the price
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    direction TEXT NOT NULL,      -- 'above' (bid rises to it) | 'below' (bid falls to it), from the bid when set
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    triggered_at INTEGER          -- set once when reached (claimed atomically: one push across processes)
);
CREATE TABLE IF NOT EXISTS notify_log (
    key TEXT PRIMARY KEY,     -- one row per notification ever sent (dedupe across processes)
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    source TEXT NOT NULL,         -- live | test
    run_id INTEGER,               -- blind test it came from
    ref TEXT,                     -- live: "<login>:<position_id>" (one lesson per trade)
    active INTEGER NOT NULL,      -- 1 = used in the strategy's decisions
    result_r REAL,
    verdict TEXT,
    tags TEXT,                    -- JSON list
    lesson TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_lessons_sid ON ai_lessons(strategy_id, active);
CREATE UNIQUE INDEX IF NOT EXISTS ai_lessons_ref ON ai_lessons(ref) WHERE ref IS NOT NULL;
CREATE TABLE IF NOT EXISTS ai_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER,
    created_at INTEGER NOT NULL,
    status TEXT NOT NULL,         -- running | done | error | cancelled
    params TEXT NOT NULL,         -- JSON (strategy config, period, options)
    progress TEXT,                -- JSON
    result TEXT                   -- JSON
);
CREATE TABLE IF NOT EXISTS research_runs (   -- Nattforskning (research.py)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    status TEXT NOT NULL,         -- running | done | cancelled | error
    config TEXT NOT NULL,         -- JSON
    progress TEXT,                -- JSON
    report TEXT                   -- JSON
);
CREATE TABLE IF NOT EXISTS research_items (  -- every strategy the search tried
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    score REAL NOT NULL,
    data TEXT NOT NULL            -- JSON: config, source, idea, metrics, error, final, verdict, economics
);
CREATE INDEX IF NOT EXISTS research_items_run ON research_items(run_id, score);
CREATE TABLE IF NOT EXISTS research_tried (  -- config keys a night tested (research.key_of): later nights skip them
    run_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    PRIMARY KEY (run_id, key)
);
"""


class Store:
    def __init__(self, path: str):
        # shared by the main bridge and agent-terminal processes: WAL + busy timeout for concurrent access
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=15)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=15000")
            self._db.executescript(SCHEMA)
            # columns added later (older databases)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(agents)").fetchall()}
            for col in ("name", "config"):
                if col not in cols:
                    self._db.execute(f"ALTER TABLE agents ADD COLUMN {col} TEXT")
            # the manual day across accounts: each account's last manual P/L and risk at stake today
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(day_state)").fetchall()}
            for col, typ in (("last_pnl", "REAL"), ("last_risk", "REAL"), ("last_at", "INTEGER"), ("demo", "INTEGER")):
                if col not in cols:
                    self._db.execute(f"ALTER TABLE day_state ADD COLUMN {col} {typ}")

    def get_day(self, login: int, day: str) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM day_state WHERE login=? AND day=?", (login, day)).fetchone()
        return dict(r) if r else None

    def create_day(self, login: int, day: str, start_equity: float) -> Dict:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO day_state(login, day, start_equity) VALUES (?, ?, ?)",
                             (login, day, start_equity))
        return self.get_day(login, day)  # type: ignore

    def update_day(self, login: int, day: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE day_state SET {cols} WHERE login=? AND day=?", (*fields.values(), login, day))

    def day_rows(self, day: str) -> List[Dict]:
        """Every account's row for a day (login 0 = the lock shared by all accounts)."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM day_state WHERE day=?", (day,)).fetchall()
        return [dict(r) for r in rows]

    def days(self, login: int, limit: int = 60) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM day_state WHERE login=? ORDER BY day DESC LIMIT ?",
                                    (login, limit)).fetchall()
        return [dict(r) for r in rows]

    def log(self, login: int, day: str, kind: str, code: str, message: str, payload: Optional[Dict] = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO rule_events(ts, login, day, kind, code, message, payload) VALUES (?,?,?,?,?,?,?)",
                (int(time.time()), login, day, kind, code, message, json.dumps(payload) if payload else None),
            )

    def events(self, login: int, limit: int = 100, since_id: int = 0) -> List[Dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM rule_events WHERE login=? AND id>? ORDER BY id DESC LIMIT ?", (login, since_id, limit)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"]) if d["payload"] else None
            out.append(d)
        return out

    # ---- saved MT5 accounts --------------------------------------------------
    def accounts(self) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT login, server, label, password_enc IS NOT NULL AS has_password, added_at "
                                    "FROM accounts ORDER BY added_at").fetchall()
        return [dict(r) for r in rows]

    def account_secret(self, login: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM accounts WHERE login=?", (login,)).fetchone()
        return dict(r) if r else None

    def save_account(self, login: int, server: str, label: Optional[str], password_enc: Optional[bytes]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO accounts(login, server, label, password_enc, added_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(login) DO UPDATE SET server=excluded.server, label=COALESCE(excluded.label, accounts.label), "
                "password_enc=COALESCE(excluded.password_enc, accounts.password_enc)",
                (login, server, label, password_enc, int(time.time())))

    def set_account_label(self, login: int, label: Optional[str]) -> None:
        with self._lock:
            self._db.execute("UPDATE accounts SET label=? WHERE login=?", (label, login))

    def delete_account(self, login: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM accounts WHERE login=?", (login,))

    # ---- trade archive (all accounts, see archive.py) ------------------------------
    def trade_upsert(self, login: int, demo: bool, agent_id: Optional[int], trade: Dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO trades(login, position_id, demo, agent_id, data, close_time) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(login, position_id) DO UPDATE SET demo=excluded.demo, "
                "agent_id=COALESCE(excluded.agent_id, trades.agent_id), data=excluded.data, close_time=excluded.close_time",
                (int(login), int(trade["position_id"]), int(bool(demo)), agent_id, json.dumps(trade), int(trade["close_time"])))

    def trades_query(self, since: int, login: Optional[int] = None, demo: Optional[bool] = None,
                     agent_id: Optional[int] = None) -> List[Dict]:
        q, args = "SELECT login, demo, agent_id, data FROM trades WHERE close_time >= ?", [int(since)]
        if login is not None:
            q, args = q + " AND login = ?", args + [int(login)]
        if demo is not None:
            q, args = q + " AND demo = ?", args + [int(bool(demo))]
        if agent_id is not None:
            q, args = q + " AND agent_id = ?", args + [int(agent_id)]
        with self._lock:
            rows = self._db.execute(q + " ORDER BY close_time DESC", args).fetchall()
        return [dict(json.loads(r["data"]), login=r["login"], demo=bool(r["demo"]), agent_id=r["agent_id"]) for r in rows]

    def trades_reset(self) -> None:
        """Empty the trade archive (it is rebuilt from MT5 as each account's terminal syncs)."""
        with self._lock:
            self._db.execute("DELETE FROM trades")
            self._db.execute("DELETE FROM app_settings WHERE key LIKE 'archive-backfilled-%'")

    def trade_accounts(self) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT login, MAX(demo) AS demo, COUNT(*) AS n FROM trades GROUP BY login").fetchall()
        return [dict(r) for r in rows]

    # ---- AI usage ------------------------------------------------------------------
    def usage_add(self, kind: str, provider: str, model: Optional[str], input_tokens: int = 0, output_tokens: int = 0,
                  cached_tokens: int = 0, cost_usd: float = 0.0, ts: Optional[int] = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO usage(ts, kind, provider, model, input_tokens, output_tokens, cached_tokens, cost_usd) "
                             "VALUES (?,?,?,?,?,?,?,?)", (int(ts or time.time()), kind, provider, model, int(input_tokens),
                                                          int(output_tokens), int(cached_tokens), float(cost_usd)))

    def usage_sum(self, since: int) -> List[Dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT kind, provider, COUNT(*) AS n, SUM(input_tokens) AS input, SUM(output_tokens) AS output, "
                "SUM(cached_tokens) AS cached, SUM(cost_usd) AS cost FROM usage WHERE ts >= ? GROUP BY kind, provider",
                (since,)).fetchall()
        return [dict(r) for r in rows]

    # ---- screen time (the app's own tabs) ------------------------------------------
    def screen_add(self, day: str, section: str, seconds: int) -> None:
        with self._lock:
            self._db.execute("INSERT INTO screen_time(day, section, seconds) VALUES (?,?,?) "
                             "ON CONFLICT(day, section) DO UPDATE SET seconds = seconds + excluded.seconds",
                             (day, section, int(seconds)))

    def screen_days(self, since_day: str) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT day, section, seconds FROM screen_time WHERE day >= ? ORDER BY day",
                                    (since_day,)).fetchall()
        return [dict(r) for r in rows]

    # ---- economic calendar (news.py) -------------------------------------------
    def news_upsert(self, rows: List[Dict]) -> int:
        with self._lock:
            self._db.executemany(
                "INSERT INTO news(ts, currency, impact, title, forecast, previous, source) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(ts, currency, title) DO UPDATE SET impact=excluded.impact, forecast=excluded.forecast, "
                "previous=excluded.previous",
                [(int(r["ts"]), r["currency"], r["impact"], r["title"][:200], r.get("forecast"), r.get("previous"),
                  r.get("source", "ff")) for r in rows])
        return len(rows)

    def news_between(self, since: int, until: int, currencies: Optional[List[str]] = None) -> List[Dict]:
        q, args = "SELECT * FROM news WHERE ts >= ? AND ts <= ?", [int(since), int(until)]
        if currencies:
            q += f" AND currency IN ({','.join('?' * len(currencies))})"
            args += currencies
        with self._lock:
            rows = self._db.execute(q + " ORDER BY ts", args).fetchall()
        return [dict(r) for r in rows]

    # ---- app settings (non-rule preferences only; rules live in .env) ------------
    def get_setting(self, key: str, default=None):
        with self._lock:
            r = self._db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self._db.execute("INSERT INTO app_settings(key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # ---- AI conversations ------------------------------------------------------
    def ai_create(self, title: str, provider: str, model: Optional[str]) -> Dict:
        cid, now = uuid.uuid4().hex, int(time.time())
        with self._lock:
            self._db.execute("INSERT INTO ai_conversations(id, title, provider, model, created_at, updated_at) "
                             "VALUES (?,?,?,?,?,?)", (cid, title, provider, model, now, now))
        return self.ai_get(cid)  # type: ignore[return-value]

    def ai_get(self, cid: str) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM ai_conversations WHERE id=?", (cid,)).fetchone()
        return dict(r) if r else None

    def ai_list(self, limit: int = 100) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, title, provider, model, created_at, updated_at FROM ai_conversations "
                                    "ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def ai_update(self, cid: str, **fields) -> None:
        fields["updated_at"] = int(time.time())
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE ai_conversations SET {cols} WHERE id=?", (*fields.values(), cid))

    def ai_delete(self, cid: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM ai_messages WHERE conversation_id=?", (cid,))
            self._db.execute("DELETE FROM ai_conversations WHERE id=?", (cid,))

    def ai_add_message(self, cid: str, role: str, parts: List[Dict], error: Optional[str] = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO ai_messages(conversation_id, role, parts, error, ts) VALUES (?,?,?,?,?)",
                             (cid, role, json.dumps(parts, ensure_ascii=False), error, int(time.time())))

    def ai_messages(self, cid: str) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT role, parts, error, ts FROM ai_messages WHERE conversation_id=? "
                                    "ORDER BY id", (cid,)).fetchall()
        return [dict(r, parts=json.loads(r["parts"])) for r in rows]

    # ---- strategies --------------------------------------------------------------
    def strategies(self) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM strategies ORDER BY id").fetchall()
        return [dict(r, config=_upgrade(json.loads(r["config"]))) for r in rows]

    def strategy(self, sid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM strategies WHERE id=?", (sid,)).fetchone()
        return dict(r, config=_upgrade(json.loads(r["config"]))) if r else None

    def strategy_save(self, sid: Optional[int], config: Dict) -> Dict:
        now = int(time.time())
        with self._lock:
            if sid is None:
                sid = self._db.execute("INSERT INTO strategies(name, config, created_at, updated_at) VALUES (?,?,?,?)",
                                       (config["name"], json.dumps(config), now, now)).lastrowid
            else:
                self._db.execute("UPDATE strategies SET name=?, config=?, updated_at=? WHERE id=?",
                                 (config["name"], json.dumps(config), now, sid))
        return self.strategy(sid)  # type: ignore[arg-type,return-value]

    def strategy_delete(self, sid: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM strategies WHERE id=?", (sid,))

    # ---- agents --------------------------------------------------------------------
    def agents(self, login: Optional[int] = None) -> List[Dict]:
        q, a = "SELECT * FROM agents", ()
        if login is not None:
            q, a = q + " WHERE login=?", (login,)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY id", a).fetchall()
        return [self._agent_row(r) for r in rows]

    @staticmethod
    def _agent_row(r) -> Dict:
        d = dict(r, snapshot=json.loads(r["snapshot"]) if r["snapshot"] else None)
        d["config"] = json.loads(d.get("config") or "{}") if isinstance(d.get("config"), str) else (d.get("config") or {})
        return d

    def agent(self, aid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM agents WHERE id=?", (aid,)).fetchone()
        return self._agent_row(r) if r else None

    def agent_create(self, strategy_id: int, login: int, name: Optional[str] = None, config: Optional[Dict] = None) -> Dict:
        with self._lock:
            aid = self._db.execute("INSERT INTO agents(strategy_id, login, enabled, created_at, name, config) VALUES (?,?,0,?,?,?)",
                                   (strategy_id, login, int(time.time()), name, json.dumps(config or {}))).lastrowid
        return self.agent(aid)  # type: ignore[arg-type,return-value]

    def agent_update(self, aid: int, **fields) -> None:
        if "snapshot" in fields and fields["snapshot"] is not None:
            fields["snapshot"] = json.dumps(fields["snapshot"])
        if "config" in fields and not isinstance(fields["config"], str):
            fields["config"] = json.dumps(fields["config"] or {})
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE agents SET {cols} WHERE id=?", (*fields.values(), aid))

    def agent_delete(self, aid: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM agent_events WHERE agent_id=?", (aid,))
            self._db.execute("DELETE FROM agents WHERE id=?", (aid,))

    def agent_claim(self, aid: int, runner: str, role: str, until: float, now: float) -> bool:
        """Take or renew the lease. An agent terminal (role 'agent') may take over from the main bridge."""
        steal = " OR runner_role='main'" if role == "agent" else ""
        with self._lock:
            cur = self._db.execute(
                "UPDATE agents SET runner=?, runner_role=?, lease_until=?, heartbeat=? "
                f"WHERE id=? AND enabled=1 AND (runner IS NULL OR runner=? OR lease_until<?{steal})",
                (runner, role, until, now, aid, runner, now))
        return cur.rowcount == 1

    def agent_release(self, aid: int, runner: str) -> None:
        with self._lock:
            self._db.execute("UPDATE agents SET runner=NULL, runner_role=NULL, lease_until=NULL WHERE id=? AND runner=?",
                             (aid, runner))

    def agent_log(self, aid: int, kind: str, message: str, payload: Optional[Dict] = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO agent_events(agent_id, ts, kind, message, payload) VALUES (?,?,?,?,?)",
                             (aid, int(time.time()), kind, message,
                              json.dumps(payload, ensure_ascii=False) if payload else None))

    def agent_events(self, aid: Optional[int] = None, limit: int = 100) -> List[Dict]:
        q, a = "SELECT * FROM agent_events", ()
        if aid is not None:
            q, a = q + " WHERE agent_id=?", (aid,)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit)).fetchall()
        return [dict(r, payload=json.loads(r["payload"]) if r["payload"] else None) for r in rows]

    # ---- push notifications ----------------------------------------------------------
    def push_subs(self) -> List[Dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT * FROM push_subs ORDER BY created_at").fetchall()]

    def push_subscribe(self, endpoint: str, p256dh: str, auth: str, label: Optional[str]) -> None:
        with self._lock:
            self._db.execute("INSERT INTO push_subs(endpoint, p256dh, auth, label, created_at) VALUES (?,?,?,?,?) "
                             "ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth, "
                             "label=COALESCE(excluded.label, push_subs.label)",
                             (endpoint, p256dh, auth, label, int(time.time())))

    def push_unsubscribe(self, endpoint: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))

    def notify_once(self, key: str) -> bool:
        """True the first time a key is seen (by any process sharing this database)."""
        with self._lock:
            cur = self._db.execute("INSERT OR IGNORE INTO notify_log(key, ts) VALUES (?, ?)", (key, int(time.time())))
            if cur.rowcount == 1 and int(time.time()) % 50 == 0:  # occasional cleanup
                self._db.execute("DELETE FROM notify_log WHERE ts < ?", (int(time.time()) - 90 * 86400,))
        return cur.rowcount == 1

    # ---- price alerts -------------------------------------------------------------------
    def alerts(self, symbol: Optional[str] = None, active: bool = True) -> List[Dict]:
        q, args = "SELECT * FROM price_alerts WHERE 1=1", []
        if symbol:
            q, args = q + " AND symbol=?", args + [symbol]
        if active:
            q += " AND triggered_at IS NULL"
        with self._lock:
            return [dict(r) for r in self._db.execute(q + " ORDER BY price DESC", args).fetchall()]

    def alert(self, aid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM price_alerts WHERE id=?", (aid,)).fetchone()
        return dict(r) if r else None

    def alert_add(self, symbol: str, price: float, direction: str, note: str = "") -> Dict:
        with self._lock:
            cur = self._db.execute("INSERT INTO price_alerts(symbol, price, direction, note, created_at) VALUES (?,?,?,?,?)",
                                   (symbol, float(price), direction, note, int(time.time())))
        return self.alert(int(cur.lastrowid))  # type: ignore[return-value]

    def alert_update(self, aid: int, price: float, direction: str, note: Optional[str] = None) -> Optional[Dict]:
        with self._lock:
            if note is None:
                self._db.execute("UPDATE price_alerts SET price=?, direction=? WHERE id=? AND triggered_at IS NULL", (price, direction, aid))
            else:
                self._db.execute("UPDATE price_alerts SET price=?, direction=?, note=? WHERE id=? AND triggered_at IS NULL",
                                 (price, direction, note, aid))
        return self.alert(aid)

    def alert_delete(self, aid: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM price_alerts WHERE id=?", (aid,))

    def alert_claim(self, aid: int) -> bool:
        """Mark an alert as reached; True only for the process that did it (so one push)."""
        with self._lock:
            cur = self._db.execute("UPDATE price_alerts SET triggered_at=? WHERE id=? AND triggered_at IS NULL", (int(time.time()), aid))
        return cur.rowcount == 1

    # ---- partial take-profit plans ------------------------------------------------------
    def tp_plan(self, ticket: int) -> Optional[Dict]:
        with self._lock:
            p = self._db.execute("SELECT * FROM tp_plans WHERE ticket=?", (ticket,)).fetchone()
            if not p:
                return None
            lv = self._db.execute("SELECT id, idx, price, volume, done, done_at FROM tp_levels WHERE ticket=? ORDER BY idx",
                                  (ticket,)).fetchall()
        return dict(p, breakeven=bool(p["breakeven"]), levels=[dict(x, done=bool(x["done"])) for x in lv])

    def tp_plans(self, login: int) -> List[Dict]:
        with self._lock:
            tickets = [r["ticket"] for r in self._db.execute("SELECT ticket FROM tp_plans WHERE login=?", (login,))]
        return [p for p in (self.tp_plan(t) for t in tickets) if p]

    def tp_plan_save(self, ticket: int, login: int, symbol: str, side: str, breakeven: bool, levels: List[Dict]) -> None:
        """Replace the pending levels; levels already taken stay (and keep their numbers)."""
        with self._lock:
            self._db.execute("INSERT INTO tp_plans(ticket, login, symbol, side, breakeven, created_at) VALUES (?,?,?,?,?,?) "
                             "ON CONFLICT(ticket) DO UPDATE SET breakeven=excluded.breakeven",
                             (ticket, login, symbol, side, int(breakeven), int(time.time())))
            self._db.execute("DELETE FROM tp_levels WHERE ticket=? AND done=0", (ticket,))
            start = self._db.execute("SELECT COALESCE(MAX(idx), 0) FROM tp_levels WHERE ticket=?", (ticket,)).fetchone()[0]
            for i, lv in enumerate(levels):
                self._db.execute("INSERT INTO tp_levels(ticket, idx, price, volume) VALUES (?,?,?,?)",
                                 (ticket, start + i + 1, lv["price"], lv["volume"]))
            if not levels and not self._db.execute("SELECT 1 FROM tp_levels WHERE ticket=?", (ticket,)).fetchone():
                self._db.execute("DELETE FROM tp_plans WHERE ticket=?", (ticket,))

    def tp_plan_delete(self, ticket: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM tp_levels WHERE ticket=?", (ticket,))
            self._db.execute("DELETE FROM tp_plans WHERE ticket=?", (ticket,))

    def tp_level_claim(self, level_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE tp_levels SET done=1, done_at=? WHERE id=? AND done=0", (int(time.time()), level_id))
        return cur.rowcount == 1

    def tp_level_unclaim(self, level_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE tp_levels SET done=0, done_at=NULL WHERE id=?", (level_id,))

    # ---- AI trader: lessons and blind tests (aitrader.py) ----------------------------
    def lesson_add(self, strategy_id: int, source: str, lesson: str, *, run_id: Optional[int] = None,
                   ref: Optional[str] = None, active: bool = True, result_r: Optional[float] = None,
                   verdict: Optional[str] = None, tags: Optional[List[str]] = None) -> Optional[int]:
        """None when a lesson for this ref already exists (a live trade is only reviewed once)."""
        with self._lock:
            try:
                return self._db.execute(
                    "INSERT INTO ai_lessons(strategy_id, ts, source, run_id, ref, active, result_r, verdict, tags, lesson) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (strategy_id, int(time.time()), source, run_id, ref, int(active), result_r, verdict,
                     json.dumps(tags or [], ensure_ascii=False), lesson)).lastrowid
            except sqlite3.IntegrityError:
                return None

    def lessons(self, strategy_id: Optional[int] = None, active: Optional[bool] = None, run_id: Optional[int] = None,
                limit: int = 200) -> List[Dict]:
        q, a = "SELECT * FROM ai_lessons WHERE 1=1", []
        for col, v in (("strategy_id", strategy_id), ("run_id", run_id)):
            if v is not None:
                q += f" AND {col}=?"
                a.append(v)
        if active is not None:
            q += " AND active=?"
            a.append(int(active))
        with self._lock:
            rows = self._db.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit)).fetchall()
        return [dict(r, tags=json.loads(r["tags"] or "[]"), active=bool(r["active"])) for r in rows]

    def lesson_has_ref(self, ref: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM ai_lessons WHERE ref=?", (ref,)).fetchone() is not None

    def lesson_update(self, lid: int, **fields) -> None:
        if fields:
            with self._lock:
                self._db.execute(f"UPDATE ai_lessons SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                                 (*fields.values(), lid))

    def lesson_delete(self, lid: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM ai_lessons WHERE id=?", (lid,))

    def run_create(self, strategy_id: Optional[int], params: Dict) -> int:
        with self._lock:
            return self._db.execute("INSERT INTO ai_runs(strategy_id, created_at, status, params) VALUES (?,?,?,?)",
                                    (strategy_id, int(time.time()), "running",
                                     json.dumps(params, ensure_ascii=False))).lastrowid

    def run_update(self, rid: int, **fields) -> None:
        for k in ("progress", "result", "params"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        if fields:
            with self._lock:
                self._db.execute(f"UPDATE ai_runs SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                                 (*fields.values(), rid))

    def run(self, rid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM ai_runs WHERE id=?", (rid,)).fetchone()
        return _run_row(r) if r else None

    def runs(self, strategy_id: Optional[int] = None, limit: int = 30) -> List[Dict]:
        q, a = "SELECT id, strategy_id, created_at, status, params, progress FROM ai_runs", ()
        if strategy_id is not None:
            q, a = q + " WHERE strategy_id=?", (strategy_id,)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit)).fetchall()
        return [_run_row(r) for r in rows]

    def runs_abandon(self) -> None:
        """At start-up: a run that was 'running' died with the previous process."""
        with self._lock:
            self._db.execute("UPDATE ai_runs SET status='cancelled' WHERE status='running'")

    # ---- Nattforskning ---------------------------------------------------------
    def research_create(self, config: Dict) -> int:
        with self._lock:
            return self._db.execute("INSERT INTO research_runs(created_at, status, config) VALUES (?,?,?)",
                                    (int(time.time()), "running", json.dumps(config, ensure_ascii=False))).lastrowid

    def research_update(self, rid: int, **fields) -> None:
        for k in ("progress", "report", "config"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k], ensure_ascii=False, default=str)
        if fields:
            with self._lock:
                self._db.execute(f"UPDATE research_runs SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                                 (*fields.values(), rid))

    def research_run(self, rid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM research_runs WHERE id=?", (rid,)).fetchone()
        return _json_row(r, ("config", "progress", "report")) if r else None

    def research_runs(self, limit: int = 20) -> List[Dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM research_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [_json_row(r, ("config", "progress", "report")) for r in rows]

    def research_item_add(self, run_id: int, item: Dict) -> int:
        data = {k: v for k, v in item.items() if k not in ("id", "score")}
        with self._lock:
            return self._db.execute("INSERT INTO research_items(run_id, created_at, score, data) VALUES (?,?,?,?)",
                                    (run_id, int(time.time()), float(item.get("score") or 0),
                                     json.dumps(_finite(data), ensure_ascii=False, default=str))).lastrowid

    def research_item_update(self, iid: int, fields: Dict) -> None:
        with self._lock:
            r = self._db.execute("SELECT data FROM research_items WHERE id=?", (iid,)).fetchone()
            if r:
                data = dict(json.loads(r["data"]), **fields)
                self._db.execute("UPDATE research_items SET data=? WHERE id=?",
                                 (json.dumps(_finite(data), ensure_ascii=False, default=str), iid))

    def research_items(self, run_id: int, order: str = "score", limit: int = 100) -> List[Dict]:
        q = "ORDER BY score DESC, id" if order == "score" else "ORDER BY id DESC"
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM research_items WHERE run_id=? {q} LIMIT ?", (run_id, limit)).fetchall()
        return [dict(json.loads(r["data"]), id=r["id"], score=r["score"], created_at=r["created_at"]) for r in rows]

    def research_item(self, iid: int) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM research_items WHERE id=?", (iid,)).fetchone()
        return dict(json.loads(r["data"]), id=r["id"], run_id=r["run_id"], score=r["score"]) if r else None

    def research_tried_add(self, run_id: int, key: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO research_tried(run_id, key) VALUES (?,?)", (run_id, key))

    def research_tried(self, run_id: int) -> List[str]:
        with self._lock:
            return [r["key"] for r in self._db.execute("SELECT key FROM research_tried WHERE run_id=?", (run_id,))]

    def research_item_data(self, run_id: int, min_score: Optional[float] = None) -> List[Dict]:
        """Every item of a run (config, score, error) - what a later night remembers."""
        q, args = "SELECT score, data FROM research_items WHERE run_id=?", [run_id]
        if min_score is not None:
            q += " AND score > ?"
            args.append(min_score)
        with self._lock:
            rows = self._db.execute(q + " ORDER BY score DESC", args).fetchall()
        return [dict(json.loads(r["data"]), score=r["score"]) for r in rows]

    def research_abandon(self) -> None:
        """At start-up: a search that was running died with the previous process."""
        with self._lock:
            self._db.execute("UPDATE research_runs SET status='cancelled' WHERE status='running'")


def _json_row(r, keys) -> Dict:
    d = dict(r)
    for k in keys:
        d[k] = _finite(json.loads(d[k])) if d.get(k) else None
    return d


def _finite(x):
    """JSON from older runs may hold Infinity/NaN, which can't be sent to the app: make them null."""
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_finite(v) for v in x]
    return x


def _run_row(r) -> Dict:
    d = dict(r)
    for k in ("params", "progress", "result"):
        if k in d:
            d[k] = _finite(json.loads(d[k])) if d[k] else None
    return d
