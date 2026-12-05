import subprocess

from app import agenthost, main
from tests.test_agents import EMA, H, env, make_agent  # noqa: F401


class FakeProc:
    started = []

    def __init__(self, cmd, **kw):
        self.cmd, self.code, self.pid = cmd, None, 4242
        FakeProc.started.append(self)

    def poll(self):
        return self.code

    @property
    def returncode(self):
        return self.code

    def terminate(self):
        self.code = 0

    def wait(self, t=None):
        return self.code


def test_host_keeps_one_terminal_per_account_with_enabled_agents(env, monkeypatch, tmp_path):  # noqa: F811
    c, _, _ = env
    host = agenthost.AgentHost(main.S.settings, main.S.store)
    host.enabled = True
    host.logs = tmp_path
    monkeypatch.setattr(host, "_ensure_terminal", lambda login: True)
    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    monkeypatch.setattr(agenthost, "RESTART_AFTER", 0)
    FakeProc.started.clear()
    aid = make_agent(c)  # enabled
    login = main.S.store.agent(aid)["login"]
    host.tick()
    assert len(FakeProc.started) == 1 and str(login) in FakeProc.started[0].cmd
    host.tick()  # still running: nothing new
    assert len(FakeProc.started) == 1 and host.status(login)["status"] == "running"
    FakeProc.started[0].code = 1  # it died: restarted
    host.tick()
    assert len(FakeProc.started) == 2
    c.patch(f"/agents/{aid}", json={"enabled": False}, headers=H)
    host.tick()  # no enabled agent on the account any more: stopped
    assert FakeProc.started[1].code == 0 and host.status(login) is None
