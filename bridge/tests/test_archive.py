from app import main
from app.archive import TradeArchive
from tests.test_ai import H, env  # noqa: F401


def deal(pid, entry, t, price, profit=0.0, comment=""):
    return {"position_id": pid, "entry": entry, "symbol": "XAUUSD", "side": "buy", "volume": 0.1, "price": price,
            "profit": profit, "commission": 0.0, "swap": 0.0, "fee": 0.0, "time": t, "comment": comment}


class FakeBroker:
    def __init__(self, login, demo, deals):
        self.a = {"login": login, "is_demo": demo}
        self._deals = deals

    def account(self):
        return self.a

    def deals(self, since, until):
        return self._deals


def test_journal_scopes_across_accounts_and_agents(env):  # noqa: F811
    c, _, _ = env
    import time
    now = int(time.time())
    store = main.S.store
    # a demo account with a manual trade and one by agent 7, and a live account (another terminal)
    TradeArchive(FakeBroker(111, True, [deal(1, "in", now - 900, 4000), deal(1, "out", now - 600, 4010, 10.0),
                                        deal(2, "in", now - 500, 4000, comment="agent:7"), deal(2, "out", now - 300, 3995, -5.0)]), store).sync()
    TradeArchive(FakeBroker(222, False, [deal(9, "in", now - 800, 4000), deal(9, "out", now - 100, 4020, 20.0),
                                         deal(10, "in", now - 50, 4000)]), store).sync()  # 10 still open: not archived
    get = lambda scope: c.get(f"/trades/archive?days=7&scope={scope}", headers=H).json()
    ids = lambda scope: sorted(t["position_id"] for t in get(scope) if t["login"] in (111, 222))
    assert ids("all") == [1, 2, 9]
    assert ids("demo") == [1, 2] and ids("real") == [9]
    assert ids("login:222") == [9]
    agent = get("agent:7")
    assert [t["position_id"] for t in agent] == [2] and agent[0]["net_profit"] == -5.0 and agent[0]["agent_id"] == 7
    scopes = c.get("/trades/scopes", headers=H).json()
    logins = {a["login"]: a for a in scopes["accounts"]}
    assert logins[111]["demo"] is True and logins[222]["demo"] is False and scopes["current"] in logins
