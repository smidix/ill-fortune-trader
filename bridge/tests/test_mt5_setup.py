from app.mt5_setup import _read, set_algo_trading


def test_algo_trading_is_switched_on_in_common_ini(tmp_path):
    ini = tmp_path / "config" / "common.ini"
    ini.parent.mkdir()
    ini.write_text("[Common]\r\nLogin=1\r\n[Experts]\r\nAllowDllImport=0\r\nEnabled=0\r\n[Charts]\r\nX=1\r\n", encoding="utf-16")
    assert set_algo_trading(tmp_path)
    text = _read(ini)
    assert "Enabled=1" in text and "AllowLiveTrading=1" in text and "Login=1" in text and "[Charts]" in text
    assert "Enabled=0" not in text
    assert not set_algo_trading(tmp_path)  # already on: nothing written


def test_a_fresh_terminal_gets_the_section(tmp_path):
    assert set_algo_trading(tmp_path)
    assert "[Experts]" in _read(tmp_path / "config" / "common.ini")


def test_max_bars_is_raised_but_never_lowered(tmp_path):
    from app.mt5_setup import MAX_BARS
    ini = tmp_path / "config" / "common.ini"
    ini.parent.mkdir()
    ini.write_text("[Common]\r\n[Charts]\r\nMaxBars=100000\r\n[Experts]\r\n", encoding="utf-16")
    assert set_algo_trading(tmp_path)
    assert f"MaxBars={MAX_BARS}" in _read(ini) and "MaxBars=100000\r" not in _read(ini).replace("\r\n", "\r")
    ini.write_text("[Charts]\r\nMaxBars=99999999\r\n", encoding="utf-16")
    set_algo_trading(tmp_path)
    assert "MaxBars=99999999" in _read(ini)
