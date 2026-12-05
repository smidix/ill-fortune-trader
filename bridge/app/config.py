"""Bridge configuration. Everything comes from environment variables (.env on the server).

Rule settings live ONLY here - there is no API to change them, so the frontend cannot weaken them.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _list(name: str, default: str) -> List[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def _lots(name: str) -> Dict[str, float]:
    """RULE_MAX_LOT_BY_SYMBOL=XAUUSD=0.3,BTCUSD=0.5 -> {"XAUUSD": 0.3, "BTCUSD": 0.5}."""
    out: Dict[str, float] = {}
    for part in os.getenv(name, "").split(","):
        sym, _, val = part.partition("=")
        if sym.strip() and val.strip():
            out[sym.strip()] = float(val)
    return out


def _base(sym: str) -> str:
    return sym.split(".")[0].upper()  # XAUUSD.s -> XAUUSD (broker suffixes)


@dataclass(frozen=True)
class RuleConfig:
    max_lot: float = 0.05                     # for symbols without their own cap below
    max_lot_by_symbol: Dict[str, float] = field(default_factory=dict)
    max_open_positions: int = 1
    daily_loss_limit: float = 50.0           # USD, positive number. -50 => lock
    profit_target_min: float = 25.0          # "Klar för idag" from here
    profit_target_max: float = 50.0
    lock_on_profit_target: bool = False      # also lock new trades once target is reached
    allow_sl_widening: bool = False          # moving SL further away from entry is a rule break
    risk_within_daily_limit: bool = True     # loss at SL may not exceed what is left of today's limit
    allow_real_account: bool = False         # refuse orders unless the MT5 account is a demo account

    def lot_cap(self, sym: str) -> float:
        """Max lot for a manual order in this symbol: its own cap (matched with or without the broker's suffix),
        else RULE_MAX_LOT."""
        if sym in self.max_lot_by_symbol:
            return self.max_lot_by_symbol[sym]
        return next((v for k, v in self.max_lot_by_symbol.items() if _base(k) == _base(sym)), self.max_lot)

    @staticmethod
    def from_env() -> "RuleConfig":
        return RuleConfig(
            max_lot=_float("RULE_MAX_LOT", 0.05),
            max_lot_by_symbol=_lots("RULE_MAX_LOT_BY_SYMBOL"),
            max_open_positions=int(_float("RULE_MAX_OPEN_POSITIONS", 1)),
            daily_loss_limit=abs(_float("RULE_DAILY_LOSS_LIMIT", 50.0)),
            profit_target_min=_float("RULE_PROFIT_TARGET_MIN", 25.0),
            profit_target_max=_float("RULE_PROFIT_TARGET_MAX", 50.0),
            lock_on_profit_target=_bool("RULE_LOCK_ON_PROFIT_TARGET", False),
            allow_sl_widening=_bool("RULE_ALLOW_SL_WIDENING", False),
            risk_within_daily_limit=_bool("RULE_RISK_WITHIN_DAILY_LIMIT", True),
            allow_real_account=_bool("ALLOW_REAL_ACCOUNT", False),
        )


@dataclass(frozen=True)
class Settings:
    mode: str                       # "mock" (local dev) or "mt5" (Windows server)
    api_key: str
    symbols: List[str]
    trading_tz: str
    db_path: str
    allowed_origins: List[str]
    mt5_path: Optional[str]
    mt5_login: Optional[int]
    mt5_password: Optional[str]
    mt5_server: Optional[str]
    rules: RuleConfig = field(default_factory=RuleConfig)
    mt5_portable: bool = False      # terminal keeps its data in its own folder (needed for extra agent terminals)
    web_url: str = "http://127.0.0.1:3000"  # the Next.js server, for journal notes (server-to-server)
    push_contact: str = "mailto:admin@example.com"  # required by the push services in the VAPID claim

    @staticmethod
    def from_env() -> "Settings":
        key = _str("BRIDGE_API_KEY")
        if len(key) < 32:
            raise RuntimeError("BRIDGE_API_KEY must be set and at least 32 characters long")
        login = _str("MT5_LOGIN")
        return Settings(
            mode=_str("BRIDGE_MODE", "mock").lower(),
            api_key=key,
            symbols=_list("SYMBOLS", "XAUUSD,BTCUSD"),
            trading_tz=_str("TRADING_TZ", "Europe/Stockholm"),
            db_path=_str("BRIDGE_DB", "bridge.db"),
            allowed_origins=_list("ALLOWED_ORIGINS", "http://localhost:3000"),
            mt5_path=_str("MT5_PATH") or None,
            mt5_login=int(login) if login else None,
            mt5_password=_str("MT5_PASSWORD") or None,
            mt5_server=_str("MT5_SERVER") or None,
            rules=RuleConfig.from_env(),
            mt5_portable=_bool("MT5_PORTABLE", False),
            web_url=_str("WEB_INTERNAL_URL", "http://127.0.0.1:3000").rstrip("/"),
            push_contact=_str("PUSH_CONTACT", "mailto:admin@example.com"),
        )
