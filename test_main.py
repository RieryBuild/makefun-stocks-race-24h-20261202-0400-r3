"""Tests for main.py (stocks-race-24h r3). Self-contained: synthetic bars
only, no kit dataset needed. Run: python3 test_main.py
"""
import ast
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "vendor"))
import makefun_bars
import main as M

OPENING_MS = M.OPENING_MS
DEV_FIRST_CLOSE = 1796097600000  # 2026-12-01T04:00:00Z (dev window start)
RACE_FIRST_CLOSE = 1796271300000  # 2026-12-03T04:15:00Z (race window start)
BASE_PX = {"NVDAX": 1_800_000_000, "QQQX": 6_000_000_000,
           "SPYX": 6_500_000_000, "TSLAX": 4_000_000_000}
MINTS = {"NVDAX": "Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh",
         "QQQX": "Xs8S1uUs1zvS2p7iwtsG3b6fkhpvmwz4GYU3gWAmWHZ",
         "SPYX": "XsoCS1TfEyfFhfvj8EtZ528L3CaKBDBRqRapnBbDF2W",
         "TSLAX": "XsDoVfqeBukxuZHWhdvWHBhgEHjGNst4MLodqsJHzoB"}


def make_hello(first_close_ms):
    return {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1", "seed": "1",
        "symbols": [{"symbol": s, "mint": MINTS[s], "price_scale": 7,
                     "qty_scale": 8} for s in M.SYMS],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "1000000000"},
        "bar_interval": "1m", "first_close_ms": first_close_ms,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 5000, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
    }


def make_batch(seq, closes, cash=1_000_000_000, positions=None):
    bars = []
    for s in M.SYMS:
        c = closes[s]
        bars.append({"symbol": s, "t": 1796097600000 + seq * 60000,
                     "o": str(c), "h": str(c), "l": str(c), "c": str(c),
                     "v": None, "o_depth": ["1000000000000"],
                     "c_depth": ["1000000000000"]})
    return {"type": "batch", "seq": seq,
            "t": 1796097600000 + seq * 60000, "bars": bars, "fills": [],
            "account": {"cash_quote_units": str(cash),
                        "positions": positions or [],
                        "equity_quote_units": str(cash)}}


def drive(bot, first_close_ms, closes_list):
    """Drive a Bot over a list of per-bar closes; return [(seq, orders)]."""
    state = makefun_bars.BarsState(make_hello(first_close_ms))
    bot.on_hello(state)
    out = []
    for seq, closes in enumerate(closes_list):
        batch = make_batch(seq, closes)
        state.apply_batch(batch)
        out.append((seq, bot.on_batch(state, batch)))
    return out


def flat_closes(n, scale=1.0):
    return [{s: int(BASE_PX[s] * scale) for s in M.SYMS} for _ in range(n)]


def wavy_closes(n):
    """Deterministic wavy series: dips and breakouts for the race logic."""
    out = []
    for k in range(n):
        row = {}
        for s in M.SYMS:
            base = BASE_PX[s]
            f = 1.0 + 0.02 * math.sin(k / 17.0) + 0.008 * math.sin(k / 5.0)
            if 70 <= (k % 90) < 75:
                f *= 0.985  # a 1.5% dip: trips the 60 bps MR threshold
            row[s] = int(base * f)
        out.append(row)
    return out


def test_schedule_shape():
    sched = M.decode_schedule()
    total = sum(len(v) for v in sched.values())
    assert total == 493, f"schedule actions {total} != 493"
    assert min(sched) == 22 and max(sched) == 1438, (
        f"bar range {min(sched)}..{max(sched)} != 22..1438")
    syms = {sym for v in sched.values() for (sym, _, _) in v}
    assert syms == set(M.PRIORITY), f"symbols {syms}"
    per_sym = {s: 0 for s in M.PRIORITY}
    for v in sched.values():
        for (sym, _, _) in v:
            per_sym[sym] += 1
    assert per_sym == {"NVDAX": 332, "TSLAX": 110, "QQQX": 38, "SPYX": 13}, per_sym
    print("schedule shape PASS (493 actions, bars 22..1438)")


def test_mode_detection():
    b1 = M.Bot()
    st = makefun_bars.BarsState(make_hello(DEV_FIRST_CLOSE))
    b1.on_hello(st)
    assert b1.mode == "dev", b1.mode
    b2 = M.Bot()
    st2 = makefun_bars.BarsState(make_hello(RACE_FIRST_CLOSE))
    b2.on_hello(st2)
    assert b2.mode == "race", b2.mode
    b3 = M.Bot()
    st3 = makefun_bars.BarsState(make_hello(OPENING_MS))
    b3.on_hello(st3)
    assert b3.mode == "race", "first_close == OPENING_MS must be race"
    print("mode detection PASS (dev < OPENING_MS <= race)")


def test_dev_smoke():
    # Fixed account, no positions: the 5 buys at bars 22-26 emit, the
    # sells at 31-36 clamp to zero and are skipped. Expect 5 orders.
    rows = drive(M.Bot(), DEV_FIRST_CLOSE, flat_closes(120))
    orders = [o for (_, os_) in rows for o in os_]
    assert len(orders) == 5, f"dev smoke orders {len(orders)} != 5"
    assert all(o["side"] == "buy" for o in orders)
    assert [o["symbol"] for o in orders] == ["NVDAX"] * 5
    assert [int(o["notional_quote_units"]) for o in orders] == [
        100_000_000, 100_000_000, 100_000_000, 100_000_000, 75_000_000]
    print("dev smoke PASS (5 orders / 120 bars)")


def test_race_smoke():
    # Fill simulation (positions update), so sells can fire: the wavy
    # series must trip at least one MR dip buy and one exit sell.
    import test_guard
    wavy = wavy_closes(400)
    bars = {s: [{"o": wavy[k][s], "h": wavy[k][s], "l": wavy[k][s],
                 "c": wavy[k][s], "o_depth": [10 ** 12],
                 "c_depth": [10 ** 12]} for k in range(400)]
            for s in M.SYMS}
    orders_by_bar, _, _ = test_guard.run_race(bars)
    orders = [o for v in orders_by_bar.values() for o in v]
    assert isinstance(orders, list)
    buys = [o for o in orders if o["side"] == "buy"]
    sells = [o for o in orders if o["side"] == "sell"]
    assert len(buys) >= 1, "race smoke: no buys"
    assert len(sells) >= 1, "race smoke: no sells"
    for o in orders:
        assert o["max_slippage_bps"] == M.RACE_SLIP_BPS
        assert o["symbol"] in M.SYMS
    print(f"race smoke PASS ({len(orders)} orders: {len(buys)} buys, "
          f"{len(sells)} sells / 400 bars)")


def test_determinism():
    for first_close in (DEV_FIRST_CLOSE, RACE_FIRST_CLOSE):
        rows1 = drive(M.Bot(), first_close, wavy_closes(200))
        rows2 = drive(M.Bot(), first_close, wavy_closes(200))
        assert rows1 == rows2, "non-deterministic order stream"
    print("determinism PASS (200 bars x2, both modes)")


def test_stdlib_only():
    tree = ast.parse(open(os.path.join(HERE, "main.py")).read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module.split(".")[0])
    # Only stdlib + the vendored kit shim may be imported.
    allowed = {"os", "sys", "base64", "makefun_bars"}
    assert mods <= allowed, f"non-stdlib imports: {mods - allowed}"
    print(f"stdlib-only PASS (imports: {sorted(mods)})")


def test_dev_clamps():
    # A sell with no position is skipped. Bar 31 is the first scheduled
    # NVDAX sell; drive there with no position and expect no order.
    bot = M.Bot()
    state = makefun_bars.BarsState(make_hello(DEV_FIRST_CLOSE))
    bot.on_hello(state)
    for seq in range(32):
        batch = make_batch(seq, {s: BASE_PX[s] for s in M.SYMS})
        state.apply_batch(batch)
        orders = bot.on_batch(state, batch)
        if seq == 31:
            assert orders == [], f"bar 31 sell without position: {orders}"
    print("dev clamps PASS (sell without position skipped)")


if __name__ == "__main__":
    test_schedule_shape()
    test_mode_detection()
    test_dev_smoke()
    test_race_smoke()
    test_determinism()
    test_stdlib_only()
    test_dev_clamps()
    print("ALL TESTS PASS")
