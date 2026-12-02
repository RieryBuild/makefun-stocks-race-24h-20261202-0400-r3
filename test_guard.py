"""Guard tests for main.py (stocks-race-24h-20261202-0400 r3).

The trade-count guard buys $100 slices at bars 1200 and 1320 when
fewer than 20 trades have happened, so the bot always clears the
race's minimum-trade guardrail. Run: python3 test_guard.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import main

SYMS = main.SYMS
FLAT = 1_900_000_000


def _flat_scalper():
    sc = main.RaceScalper()
    return sc


class TestGuard(unittest.TestCase):
    def test_guard_fires_at_1200_on_flat_bars(self):
        sc = _flat_scalper()
        qty = {s: 0 for s in SYMS}
        # Flat closes: no dip, no breakout, so no trades before bar 1200.
        for k in range(1200):
            for s in SYMS:
                sc.note_close(s, FLAT)
            out = sc.decide(k, 1_000_000_000, qty)
            self.assertEqual(out, [], f"bar {k}")
        self.assertEqual(sc.trades, 0)
        # Bar 1200: guard fires (0 trades < 20). need = (20-0+1)//2 = 10,
        # but only 4 symbols are free, so it places 4 x $100.
        for s in SYMS:
            sc.note_close(s, FLAT)
        out = sc.decide(1200, 1_000_000_000, qty)
        self.assertEqual(len(out), 4)
        for sym, side, amt, slip in out:
            self.assertEqual(side, "buy")
            self.assertEqual(amt, 100_000_000)
            self.assertEqual(slip, main.RACE_SLIP)
        self.assertEqual(sc.trades, 4)
        self.assertEqual({o[0] for o in out}, set(SYMS))

    def test_guard_skips_symbols_already_holding(self):
        sc = _flat_scalper()
        qty = {s: 0 for s in SYMS}
        for k in range(1200):
            for s in SYMS:
                sc.note_close(s, FLAT)
            sc.decide(k, 1_000_000_000, qty)
        for s in SYMS:
            sc.note_close(s, FLAT)
        out = sc.decide(1200, 1_000_000_000, qty)
        self.assertEqual(len(out), 4)
        # Simulate the fills: the four symbols now hold positions.
        qty = {s: 50_000_000 for s in SYMS}
        for k in range(1201, 1320):
            for s in SYMS:
                sc.note_close(s, FLAT)
            out = sc.decide(k, 900_000_000, qty)
            self.assertEqual(out, [], f"bar {k}")
        # Bar 1320: guard wants to fire (4 trades < 20) but every
        # symbol already holds a position, so it places nothing.
        for s in SYMS:
            sc.note_close(s, FLAT)
        out = sc.decide(1320, 900_000_000, qty)
        self.assertEqual(out, [])
        self.assertEqual(sc.trades, 4)

    def test_guard_position_exits_on_target(self):
        sc = _flat_scalper()
        qty = {s: 0 for s in SYMS}
        for k in range(1200):
            for s in SYMS:
                sc.note_close(s, FLAT)
            sc.decide(k, 1_000_000_000, qty)
        for s in SYMS:
            sc.note_close(s, FLAT)
        out = sc.decide(1200, 1_000_000_000, qty)
        self.assertEqual(len(out), 4)
        # The guard buys set mode "mr" with entry = the flat close.
        # Fill them, then lift the price to entry + 100 bps (the MR
        # target): every guard position must exit on the next decide.
        qty = {s: 50_000_000 for s in SYMS}
        rise = 1_900_000_000 * 101 // 100
        for s in SYMS:
            sc.note_close(s, rise)
        out = sc.decide(1201, 900_000_000, qty)
        sells = [o for o in out if o[1] == "sell"]
        self.assertEqual(len(sells), 4)
        for sym, side, amt, slip in sells:
            self.assertEqual(amt, 50_000_000)
            self.assertEqual(slip, main.RACE_SLIP)
        self.assertEqual(sc.trades, 8)

    def test_guard_on_dev_bars_ntrades_at_1200(self):
        build = "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r3-build"
        try:
            sys.path.insert(0, build)
            import race_lab
            import sim
        except ImportError:
            self.skipTest("race lab tooling not available")
        bars = race_lab.BARS
        sc = main.RaceScalper()
        cash = sim.START_CASH
        qty = {s: 0 for s in sim.SYMS}
        pending = []
        trades_at_1200 = None
        for k in range(1440):
            closes = {s: bars[s][k]["c"] for s in sim.SYMS}
            for s in sim.SYMS:
                sc.note_close(s, closes[s])
            # Resolve pending fills at this bar's open.
            pools = {}
            new_pending = []
            for (sym, side, amount, close_ref) in pending:
                bar = bars[sym][k]
                pool = pools.get(sym)
                if pool is None:
                    pool = sim.Pool.of(bar["o_depth"])
                    pools[sym] = pool
                if side == "buy":
                    price, spend, fee, qgot, after = sim.buy_fill(
                        amount, bar["o"], pool)
                    if price * sim.BPS > close_ref * (sim.BPS + 200) or qgot == 0:
                        continue
                    pools[sym] = after
                    cash -= amount
                    qty[sym] += qgot
                else:
                    price, gross, fee, proceeds, after = sim.sell_fill(
                        amount, bar["o"], pool)
                    if price * sim.BPS < close_ref * (sim.BPS - 200):
                        continue
                    pools[sym] = after
                    cash += proceeds
                    qty[sym] -= amount
            pending = new_pending
            if k == 1439:
                break
            out = sc.decide(k, cash, qty)
            if k == 1200:
                trades_at_1200 = sc.trades
            for (sym, side, amount, slip) in out:
                pending.append((sym, side, amount, closes[sym]))
        # The coordinator recorded 14 trades by bar 1200 on the dev
        # bars, and the guard bought nothing there (every symbol held
        # a position at both guard bars).
        self.assertEqual(trades_at_1200, 14)


if __name__ == "__main__":
    unittest.main(verbosity=2)
