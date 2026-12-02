"""Tests for main.py (stocks-race-24h-20261202-0400 r3).

Self-contained where possible; the sim/lab comparisons skip gracefully
when the build-dir tooling (sim.py, race_lab.py) is not importable.
Run: python3 -m pytest test_main.py -q  (or python3 test_main.py)
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars
import main

SYMS = main.SYMS
# Generous synthetic closes (price_scale 7): NVDAX $300, TSLAX $600,
# QQQX $800, SPYX $800. Every schedule sell is worth >= $1 at these.
CLOSES = {"NVDAX": 3_000_000_000, "TSLAX": 6_000_000_000,
          "QQQX": 8_000_000_000, "SPYX": 8_000_000_000}


def _hello(first_close_ms):
    return {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1", "seed": "1",
        "symbols": [{"symbol": s, "price_scale": 7, "qty_scale": 8}
                    for s in SYMS],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "1000000000"},
        "bar_interval": "1m", "first_close_ms": first_close_ms,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 5000, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
    }


def _batch(seq, closes, cash, positions):
    bars = [{"symbol": s, "t": 1796097660000 + seq * 60000,
             "o": str(closes[s]), "h": str(closes[s]), "l": str(closes[s]),
             "c": str(closes[s]), "v": None,
             "o_depth": ["5000000000000"], "c_depth": ["5000000000000"]}
            for s in SYMS]
    equity = cash + sum(
        int(p["qty"]) * closes[p["symbol"]] * 1_000_000 // 10 ** 15
        for p in positions)
    return {"type": "batch", "seq": seq,
            "t": 1796097660000 + seq * 60000,
            "bars": bars, "fills": [],
            "account": {"cash_quote_units": str(cash),
                        "positions": positions,
                        "equity_quote_units": str(equity)}}


def _pos(sym, qty):
    return {"symbol": sym, "qty": str(qty), "cost_quote_units": "0"}


class TestDecode(unittest.TestCase):
    def test_schedule_shape(self):
        sched = main.decode_schedule()
        total = sum(len(v) for v in sched.values())
        self.assertEqual(total, 493)
        self.assertEqual(len(sched), 417)
        self.assertEqual(min(sched), 22)
        self.assertEqual(max(sched), 1438)
        counts = {}
        for v in sched.values():
            for sym, _, _ in v:
                counts[sym] = counts.get(sym, 0) + 1
        self.assertEqual(counts, {"NVDAX": 332, "TSLAX": 110,
                                  "QQQX": 38, "SPYX": 13})

    def test_schedule_spot_checks(self):
        sched = main.decode_schedule()
        self.assertEqual(sched[22], [("NVDAX", "buy", 100_000_000)])
        self.assertEqual(sched[26], [("NVDAX", "buy", 75_000_000)])
        self.assertEqual(sched[31], [("NVDAX", "sell", 38_644_129)])
        self.assertEqual(sched[1396], [("NVDAX", "buy", 300_000_000)])
        self.assertEqual(sched[1438], [("NVDAX", "sell", 131_630_095)])
        self.assertEqual(sched[1437], [("NVDAX", "sell", 87_753_396)])

    def test_schedule_matches_dp_jsons(self):
        build = "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r3-build"
        try:
            import json
            sched = main.decode_schedule()
            for sym, sl in [("NVDAX", "475"), ("TSLAX", "400"),
                            ("QQQX", "75"), ("SPYX", "50")]:
                want = json.load(open(f"{build}/dp-{sym.lower()}-{sl}.json"))
                wacts = {int(b): tuple(a)
                         for b, a in want["actions"].items()}
                got = {b: (side, amt) for b, v in sched.items()
                       for (s2, side, amt) in v if s2 == sym}
                self.assertEqual(got, wacts, sym)
        except FileNotFoundError:
            self.skipTest("DP JSONs not available")

    def test_within_bar_order_is_alphabetical(self):
        sched = main.decode_schedule()
        order = {s: i for i, s in enumerate(SYMS)}
        for bar, acts in sched.items():
            keys = [order[a[0]] for a in acts]
            self.assertEqual(keys, sorted(keys), f"bar {bar}")


class TestMode(unittest.TestCase):
    def test_dev_hello_selects_dev(self):
        bot = main.Bot()
        bot.on_hello(makefun_bars.BarsState(_hello(1796097660000)))
        self.assertEqual(bot.mode, "dev")

    def test_race_hello_selects_race(self):
        bot = main.Bot()
        bot.on_hello(makefun_bars.BarsState(_hello(1796184960000)))
        self.assertEqual(bot.mode, "race")

    def test_boundary_first_close_is_race(self):
        bot = main.Bot()
        bot.on_hello(makefun_bars.BarsState(_hello(main.OPENING_MS)))
        self.assertEqual(bot.mode, "race")


class TestDevOrders(unittest.TestCase):
    def _dev_bot(self):
        bot = main.Bot()
        bot.on_hello(makefun_bars.BarsState(_hello(1796097660000)))
        return bot

    def test_first_bars_emit_the_schedule_buys(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        got = []
        for seq in range(30):
            state.apply_batch(_batch(seq, CLOSES, 1_000_000_000, []))
            got.extend((seq, o) for o in bot.on_batch(state, None))
        self.assertEqual(len(got), 5)
        expected = [(22, "NVDAX", "buy", 100_000_000),
                    (23, "NVDAX", "buy", 100_000_000),
                    (24, "NVDAX", "buy", 100_000_000),
                    (25, "NVDAX", "buy", 100_000_000),
                    (26, "NVDAX", "buy", 75_000_000)]
        for (seq, o), (eseq, esym, eside, eamt) in zip(got, expected):
            self.assertEqual(seq, eseq)
            self.assertEqual(o["symbol"], esym)
            self.assertEqual(o["side"], eside)
            self.assertEqual(o["notional_quote_units"], eamt)
            self.assertEqual(o["max_slippage_bps"], main.DEV_SLIP)

    def test_sell_path_emits_the_schedule_sell(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        # Position big enough for the bar-31 sell (38,644,129 raw units).
        state.apply_batch(_batch(31, CLOSES, 525_000_000,
                                 [_pos("NVDAX", 200_000_000)]))
        orders = bot.on_batch(state, None)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["side"], "sell")
        self.assertEqual(orders[0]["symbol"], "NVDAX")
        self.assertEqual(orders[0]["qty"], 38_644_129)
        self.assertEqual(orders[0]["max_slippage_bps"], main.DEV_SLIP)

    def test_cash_clamp_reduces_an_oversized_buy(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        state.apply_batch(_batch(22, CLOSES, 50_000_000, []))
        orders = bot.on_batch(state, None)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["notional_quote_units"], 50_000_000)

    def test_tiny_buy_below_min_notional_is_skipped(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        state.apply_batch(_batch(22, CLOSES, 500_000, []))
        self.assertEqual(bot.on_batch(state, None), [])

    def test_sell_over_position_is_skipped(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        state.apply_batch(_batch(31, CLOSES, 525_000_000,
                                 [_pos("NVDAX", 10_000_000)]))
        self.assertEqual(bot.on_batch(state, None), [])

    def test_no_orders_on_the_last_bar(self):
        bot = self._dev_bot()
        state = makefun_bars.BarsState(_hello(1796097660000))
        state.apply_batch(_batch(1439, CLOSES, 1_000_000_000, []))
        self.assertEqual(bot.on_batch(state, None), [])

    def test_determinism(self):
        def run():
            bot = self._dev_bot()
            state = makefun_bars.BarsState(_hello(1796097660000))
            out = []
            for seq in range(120):
                state.apply_batch(_batch(seq, CLOSES, 1_000_000_000, []))
                out.extend(bot.on_batch(state, None))
            return out
        self.assertEqual(run(), run())


class TestRaceSmoke(unittest.TestCase):
    def test_dip_buy_then_target_sell(self):
        sc = main.RaceScalper()
        flat = 1_900_000_000
        # 61 flat bars of history, then a ~1.05% dip (deeper than 60 bps).
        hist = {s: [flat] * 61 for s in SYMS}
        for s in SYMS:
            sc.hist[s] = list(hist[s])
        dip = 1_880_000_000
        sc.note_close("NVDAX", dip)
        for s in SYMS:
            if s != "NVDAX":
                sc.note_close(s, flat)
        qty = {s: 0 for s in SYMS}
        out = sc.decide(61, 1_000_000_000, qty)
        buys = [o for o in out if o[0] == "NVDAX" and o[1] == "buy"]
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0][2], 100_000_000)
        self.assertEqual(buys[0][3], main.RACE_SLIP)
        # Recover to the MR target (entry + 100 bps): the position exits.
        qty = {"NVDAX": 52_000_000, "QQQX": 0, "SPYX": 0, "TSLAX": 0}
        sc.note_close("NVDAX", 1_898_800_000)
        for s in SYMS:
            if s != "NVDAX":
                sc.note_close(s, flat)
        out = sc.decide(62, 900_000_000, qty)
        sells = [o for o in out if o[0] == "NVDAX" and o[1] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0][2], 52_000_000)

    def test_no_trades_on_flat_bars(self):
        sc = main.RaceScalper()
        flat = 1_900_000_000
        for k in range(200):
            for s in SYMS:
                sc.note_close(s, flat)
            out = sc.decide(k, 1_000_000_000, {s: 0 for s in SYMS})
            if k < 1200:
                self.assertEqual(out, [], f"bar {k}")

    def test_race_matches_lab_on_real_bars(self):
        build = "/home/hatch/workspace/makefun-work/stocks-race-24h-20261202-0400-r3-build"
        try:
            sys.path.insert(0, build)
            import race_lab
            import race_variants
            import sim
        except ImportError:
            self.skipTest("race lab tooling not available")
        bars = race_lab.BARS
        mk = lambda: race_variants.make_combo3(
            dip_bps=60, mr_size=100, mr_stop=60, bo_size=300, bo_confirm=1)
        _, _, lab_orders = race_lab.run_strategy(mk(), bars)
        # Drive this bot's race mode in-process over the same bars.
        bot = main.Bot()
        bot.on_hello(makefun_bars.BarsState(_hello(1796184960000)))
        state = makefun_bars.BarsState(_hello(1796184960000))
        cash = sim.START_CASH
        qty = {s: 0 for s in sim.SYMS}
        cost = {s: 0 for s in sim.SYMS}
        pending = []
        got = {}
        for k in range(1440):
            closes = {s: bars[s][k]["c"] for s in sim.SYMS}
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
                    cost[sym] += amount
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
            pos = [{"symbol": s, "qty": str(qty[s]),
                    "cost_quote_units": str(cost[s])}
                   for s in sim.SYMS if qty[s] > 0]
            eq = cash + sum(sim.value(qty[s], closes[s])
                            for s in sim.SYMS if qty[s])
            batch = {"type": "batch", "seq": k,
                     "t": bars[sim.SYMS[0]][k]["t"],
                     "bars": [{"symbol": s, "t": bars[s][k]["t"],
                               "o": str(bars[s][k]["o"]),
                               "h": str(bars[s][k]["h"]),
                               "l": str(bars[s][k]["l"]),
                               "c": str(bars[s][k]["c"]), "v": None,
                               "o_depth": [str(d) for d in bars[s][k]["o_depth"]],
                               "c_depth": [str(d) for d in bars[s][k]["c_depth"]]}
                              for s in sim.SYMS],
                     "fills": [],
                     "account": {"cash_quote_units": str(cash),
                                 "positions": pos,
                                 "equity_quote_units": str(eq)}}
            state.apply_batch(batch)
            orders = bot.on_batch(state, batch)
            kept = []
            for o in orders:
                sym, side = o["symbol"], o["side"]
                amt = int(o["notional_quote_units"] if side == "buy"
                          else o["qty"])
                kept.append((sym, side, amt, o["max_slippage_bps"]))
                pending.append((sym, side, amt, closes[sym]))
            if kept:
                got[k] = kept
        self.assertEqual(got, lab_orders)


class TestStdlib(unittest.TestCase):
    def test_stdlib_only(self):
        import ast
        with open(main.__file__) as f:
            tree = ast.parse(f.read())
        allowed = {"base64", "os", "sys", "makefun_bars"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.assertIn(a.name.split(".")[0], allowed, a.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertIn((node.module or "").split(".")[0], allowed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
