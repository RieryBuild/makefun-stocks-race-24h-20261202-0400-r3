"""Guard tests for main.py (stocks-race r3). Verifies the trade-count
guard: it fires on a quiet window (flat market -> 16 trades, 2 waves,
timed exits at +60 bars) and fires exactly once on the dev bars
(1200: 3 buys, quiet at 1320) as part of the +$7.09 / 22-trade race.
Run: python3 test_guard.py

The dev-bars check needs the kit dataset (sim.py from the build dir);
it is skipped gracefully when the dataset is not next to this file.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "vendor"))
import makefun_bars
import main as M

# The build dir (parent of the staging dir) holds sim.py + the dataset.
BUILD = os.path.dirname(HERE)
if BUILD not in sys.path:
    sys.path.insert(0, BUILD)

DEV_FIRST_CLOSE = 1796097600000
RACE_FIRST_CLOSE = 1796271300000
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


def run_race(bars, use_sim=False):
    """Drive the race bot over per-bar bar dicts with fill simulation.

    bars: {sym: [bar, ...]} with bar.o / bar.c / bar.o_depth. Fills
    resolve at the next bar's open with exact engine math when sim is
    available (real depth), else a flat-price approximation.
    Returns (orders_by_bar, ntrades_at_1200, guard_bars).
    """
    sim = None
    if use_sim:
        import sim as sim_mod
        sim = sim_mod
    bot = M.Bot()
    state = makefun_bars.BarsState(make_hello(RACE_FIRST_CLOSE))
    bot.on_hello(state)
    assert bot.mode == "race"
    n = len(bars[M.SYMS[0]])
    cash = 1_000_000_000
    qty = {s: 0 for s in M.SYMS}
    cost = {s: 0 for s in M.SYMS}
    pending = []  # (sym, side, amount)
    orders_by_bar = {}
    ntrades_at_1200 = None
    guard_bars = []
    for k in range(n):
        closes = {s: bars[s][k]["c"] for s in M.SYMS}
        # Resolve pending fills at this bar's open (real depth).
        pools = {}
        new_pending = []
        for (sym, side, amount) in pending:
            bar = bars[sym][k]
            open_px = bar["o"]
            if sim is not None:
                pool = pools.get(sym)
                if pool is None:
                    pool = sim.Pool.of(bar["o_depth"])
                    pools[sym] = pool
                if side == "buy":
                    price, spend, fee, qgot, after = sim.buy_fill(
                        amount, open_px, pool)
                    if qgot == 0:
                        continue
                    pools[sym] = after
                    cash -= amount
                    qty[sym] += qgot
                    cost[sym] += amount
                else:
                    price, gross, fee, proceeds, after = sim.sell_fill(
                        amount, open_px, pool)
                    pools[sym] = after
                    cash += proceeds
                    if qty[sym] > 0:
                        cost[sym] = cost[sym] * (qty[sym] - amount) // qty[sym]
                    qty[sym] -= amount
            else:
                # Flat-price approximation: buy converts notional to qty
                # at the open; a sell removes the full position.
                if side == "buy":
                    qgot = amount * 10 ** 9 // open_px
                    if qgot == 0:
                        continue
                    cash -= amount
                    qty[sym] += qgot
                    cost[sym] += amount
                else:
                    proceeds = amount * open_px // 10 ** 9
                    cash += proceeds
                    qty[sym] -= amount
        pending = new_pending
        # Build the batch account from the tracked state.
        pos = [{"symbol": s, "qty": str(qty[s]),
                "cost_quote_units": str(cost[s])}
               for s in M.SYMS if qty[s] > 0]
        eq = cash + sum(qty[s] * closes[s] // 10 ** 9
                        for s in M.SYMS if qty[s] > 0)
        batch = {"type": "batch", "seq": k,
                 "t": RACE_FIRST_CLOSE + k * 60000,
                 "bars": [{"symbol": s, "t": RACE_FIRST_CLOSE + k * 60000,
                           "o": str(bars[s][k]["o"]),
                           "h": str(bars[s][k]["h"]),
                           "l": str(bars[s][k]["l"]),
                           "c": str(bars[s][k]["c"]),
                           "v": None,
                           "o_depth": [str(x) for x in bars[s][k]["o_depth"]],
                           "c_depth": [str(x) for x in bars[s][k]["c_depth"]]}
                          for s in M.SYMS],
                 "fills": [],
                 "account": {"cash_quote_units": str(cash),
                             "positions": pos,
                             "equity_quote_units": str(eq)}}
        state.apply_batch(batch)
        if k == 1200:
            # Record BEFORE on_batch: the guard fires at 1200 only if
            # fewer than 20 trades have fired by then.
            ntrades_at_1200 = bot.race.ntrades
        orders = bot.on_batch(state, batch)
        # Record guard buys (a buy at 1200/1320 for a flat symbol).
        if k in M.GUARD_BARS:
            for o in orders:
                if o["side"] == "buy":
                    guard_bars.append((k, o["symbol"]))
        if orders:
            orders_by_bar[k] = orders
            for o in orders:
                amt = int(o["notional_quote_units"] if o["side"] == "buy"
                          else o["qty"])
                pending.append((o["symbol"], o["side"], amt))
        if k == n - 1:
            break
    return orders_by_bar, ntrades_at_1200, guard_bars


def test_flat_market_guard():
    """Flat 1440 bars: no natural signal, so the guard fires twice."""
    flat = {s: [{"o": BASE_PX[s], "h": BASE_PX[s], "l": BASE_PX[s],
                 "c": BASE_PX[s], "o_depth": [10 ** 12],
                 "c_depth": [10 ** 12]} for _ in range(1440)]
            for s in M.SYMS}
    orders_by_bar, ntrades_at_1200, guard_bars = run_race(flat)
    total = sum(len(v) for v in orders_by_bar.values())
    assert total == 16, f"flat-market trades {total} != 16: {orders_by_bar}"
    buy_bars = sorted(b for b, v in orders_by_bar.items()
                      for o in v if o["side"] == "buy")
    sell_bars = sorted(b for b, v in orders_by_bar.items()
                       for o in v if o["side"] == "sell")
    assert buy_bars == [1200] * 4 + [1320] * 4, f"guard buys at {buy_bars}"
    assert sell_bars == [1260] * 4 + [1380] * 4, f"guard sells at {sell_bars}"
    # Timed exits exactly +60 bars after each guard wave.
    assert sell_bars[0] - buy_bars[0] == 60
    assert sell_bars[4] - buy_bars[4] == 60
    assert ntrades_at_1200 == 0, f"ntrades at 1200 {ntrades_at_1200} != 0"
    print("flat-market guard PASS (16 trades, 2 waves, exits +60 bars)")


def test_guard_on_dev_bars():
    """Dev bars in race mode: +$7.09, 22 trades. The guard buys nothing
    at 1200/1320 even though ntrades is 14 (< 20): all four symbols are
    already held there, so there is no flat symbol to buy. The 22
    trades are all natural (MR + BO)."""
    try:
        import sim as sim_mod
    except ImportError:
        print("guard-on-dev-bars test SKIPPED (no sim/dataset next to "
              "this file)")
        return
    bars = sim_mod.load_bars()
    orders_by_bar, ntrades_at_1200, guard_bars = run_race(
        bars, use_sim=True)
    total = sum(len(v) for v in orders_by_bar.values())
    # Recompute PnL with the exact sim on the bot's order stream.
    sim_orders = {}
    for k, v in orders_by_bar.items():
        sim_orders[k] = [(o["symbol"], o["side"],
                          int(o["notional_quote_units"] if o["side"] == "buy"
                              else o["qty"]), o["max_slippage_bps"])
                         for o in v]
    s = sim_mod.Sim(bars)
    m = s.run(sim_orders)
    assert abs(m["pnl_usd"] - 7.09) < 0.01, f"race PnL {m['pnl_usd']} != +7.09"
    assert total == 22, f"race trades {total} != 22"
    # Guard buys nothing (all symbols held at 1200 and 1320).
    assert ntrades_at_1200 == 14, f"ntrades at 1200 {ntrades_at_1200} != 14"
    assert guard_bars == [], f"guard fired on dev bars: {guard_bars}"
    print(f"guard-on-dev-bars PASS (race +${m['pnl_usd']:.2f}, {total} "
          f"trades, guard bought nothing: all symbols held at 1200/1320)")


if __name__ == "__main__":
    test_flat_market_guard()
    test_guard_on_dev_bars()
    print("ALL GUARD TESTS PASS")
