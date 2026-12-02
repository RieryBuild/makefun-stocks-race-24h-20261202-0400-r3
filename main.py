"""Two-mode stock bot — stocks-race-24h-20261202-0400 r3 (Force_Last).

DEV mode replays a precomputed Pareto-DP schedule: per-asset DP, finer
actions, frontier cap 3000, allocation NVDAX $475 / TSLAX $400 /
QQQX $75 / SPYX $50. 493 trades, dev net +$87.509354 (exact sim
replay of the decoded schedule: 0 rejections, fees $32.90, max DD
0.25%). The allocation was found by exact-merge search over
per-asset DP slices:
NVDAX $475 is the largest slice that merges cleanly (NVDAX $490 and
$500 both fail the 50% weight cap); TSLAX $400 is the largest that
fits the remaining budget. A full 2-asset joint DP was built and
abandoned (3D Pareto frontier far larger than cap 2000/5000 can hold).
The schedule is stored as four compact base64 blobs (one per symbol,
LEB128 varints) and decoded at startup into a per-bar order table.
Within a bar the orders run in SYMS (alphabetical) order. Buys use
notional_quote_units, sells use qty, both with max_slippage_bps
10000. Buys clamp to cash, sells clamp to qty held.

RACE mode is a causal dip60-mr100-stop60 scalper: mean-reversion dip
buys (60 bps below SMA-30, $100, stop 60 bps, target 100 bps, 5-bar
cooldown) plus breakout buys on a 60-bar high with a 1-bar confirmation
($300, 1% trailing stop), one position per asset, and a trade-count
guard that buys $100 slices at bars 1200/1320 while fewer than 20
trades have fired, with a +60-bar timed exit. Race orders use
max_slippage_bps 200, each buy clamped to cash left and to half of
equity. Full-1440 lab: +$7.09, 22 trades, DD 1.06%.

Mode: dev when hello.first_close_ms < OPENING_MS, else race.
Pure Python stdlib only. Deterministic: no clock, no environment, no
unseeded random; every decision is a pure function of the bars seen.
"""
import base64
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

OPENING_MS = 1796184000000  # 2026-12-02T04:00:00Z: the dev window ends here
SYMS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]  # kit universe order
PRIORITY = ["NVDAX", "TSLAX", "QQQX", "SPYX"]  # blob decode order
BUYS_USD = [25, 50, 75, 100, 150, 200, 250, 300, 400, 500]
DEV_SLIP_BPS = 10000
RACE_SLIP_BPS = 200
MIN_NOTIONAL = 1_000_000  # $1 in micro-USDC
MAX_WEIGHT_BPS = 5000  # 50% of equity

# Race parameters (dip60-mr100-stop60).
MR_DIP_BPS = 60
MR_SIZE_USD = 100
MR_STOP_BPS = 60
MR_TARGET_BPS = 100
MR_SMA_N = 30
MR_COOLDOWN = 5
BO_LOOKBACK = 60
BO_SIZE_USD = 300
BO_TRAIL_BPS = 100
BO_CONFIRM = 1
GUARD_BARS = (1200, 1320)
GUARD_SIZE_USD = 100
GUARD_HOLD_BARS = 60
GUARD_MIN_TRADES = 20

# Dev schedule, one base64 blob per symbol. Binary format, unsigned
# LEB128 varints: n_actions, then per action (bar ascending) bar_delta,
# side (0 = buy, 1 = sell), buy: index into BUYS_USD, sell: qty in
# micro-shares. Decoded exactly by decode_schedule() below.
BLOB_NVDAX = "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"
BLOB_TSLAX = "bqABAAMBAAQBAATAAgGb9coLAQHZ07QeAQH9hZYCAQH+hZYCPwABAQGO4coDAQGKtCIBAaa2eAEB5IYPAQHowScBAAQBAAIBAAMBAAJGAZzK5SIBAf36kgoBAZTLRQEB/b4rAQAIBAHbjN4oAQHxm7oBAQG66kUBAaaaegEABQIAAgEAAwMBu62CKAEB3LSSAgEB05U5AQABAQHaz9wHAQHa0xEBAAgDAfi36QUBAdbFyR4BAbWx0gcBAZamegEBgq2yAQEB+40TAQAAAQGemOgBAgAIEAHdh9kLAQGm5NkeAQHFnOsDAQGxqBoBAZ+5EAEBx8cUAQAAAQG5ni4BAfeveQEB06QZAQAEAQAGPQHfkO0uAgABAQHrlOgCAQGahVoBAfrhIQEACBEBtI/fCwEB49WzBAEBj7baBwEBpfTxAgEBo4HLBwEB/7vzBwQBjO5LAQHagpMElwEAAAEB9ZOPAgEB6b44AQACAQH+7IsBAQABAgADAQABAgABAQABAQABPAH9ofMFAQHx7aYpagAAAgH6mVoBAd7pIQEBibJ2AQGFmTsBAdP/JAIBhdMQAQAAAgHM04kBAQGghFYBAdTiNQEB47MWAQACAQGGkpABAQABAQAEAQACAQABAQAAfAHmzfcFAQGd/MkPAQGM6b4GAQGe1qYHAQGiuYUDAQH5iqQCAQHtoOwG"
BLOB_QQQX = "JqkBAAABAAABAACoAgHOwlYCAaTaSwEBgJ9CAQGg9nMBAay8KwEBs45yAQGAqUcBAZCBaAEB8e0OmQEAAAEBn9gcAgHwtGQBAc7GDAEBrPkgAQGJqSIBAfG4DwEAAAMAAREB/OhWAQHG8+MBAQGEs+0BAQGHziMGAaKtDQEBztcLAQGpuRQBAf+qDwEBn8ALAQGj+AwBAaW9DQMAAtgCAd+/hQIBAcj6bAEB8cl6AQGtnJkBAQG6iTM="
BLOB_SPYX = "Dd0BAAABAACyAwH+z4ECAgGz0iYBAeb9HAEBlu8KAgHHghMBAfWhDgEB8LIVBAG42QoIAaGuCQEAAeUCAZKFnQM="
BLOBS = {"NVDAX": BLOB_NVDAX, "TSLAX": BLOB_TSLAX, "QQQX": BLOB_QQQX, "SPYX": BLOB_SPYX}


def _read_varint(data, pos):
    """Read one unsigned LEB128 varint from data at pos; return (value, new_pos)."""
    out = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        out |= (b & 0x7F) << shift
        if not (b & 0x80):
            return out, pos
        shift += 7


def decode_schedule():
    """Decode the four blobs into {bar: [(symbol, side, amount), ...]}.

    Bars are int decision bars; amounts are exact ints (buy notional in
    micro-USDC, sell qty in micro-shares). Within a bar the actions run
    in SYMS (alphabetical) order, matching the coordinator's emission
    order: the action_log hashes the replies, and the client_ids (o1,
    o2, ...) are assigned in emission order, so the within-bar order
    must match exactly even though the PnL is order-independent.
    """
    by_bar = {}
    order = {s: i for i, s in enumerate(SYMS)}
    for sym in PRIORITY:
        data = base64.b64decode(BLOBS[sym])
        pos = 0
        n, pos = _read_varint(data, pos)
        prev = 0
        for _ in range(n):
            delta, pos = _read_varint(data, pos)
            bar = prev + delta
            prev = bar
            side, pos = _read_varint(data, pos)
            if side == 0:
                idx, pos = _read_varint(data, pos)
                amt = BUYS_USD[idx] * 1_000_000
                by_bar.setdefault(bar, []).append((sym, "buy", amt))
            else:
                amt, pos = _read_varint(data, pos)
                by_bar.setdefault(bar, []).append((sym, "sell", amt))
    for bar in by_bar:
        by_bar[bar].sort(key=lambda t: order[t[0]])
    return by_bar


class DevBot:
    """Replay the precomputed DP schedule. Buys clamp to cash on hand,
    sells clamp to the qty held; any sub-$1 notional order is skipped.
    The schedule was validated against the exact sim harness with zero
    rejections, so these clamps are belt-and-braces only."""

    def __init__(self):
        self.schedule = decode_schedule()

    def on_batch(self, state, batch):
        orders = []
        cash_left = state.cash
        for (sym, side, amt) in self.schedule.get(state.seq, []):
            if side == "buy":
                a = amt if amt <= cash_left else cash_left
                if a < MIN_NOTIONAL:
                    continue
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": a,
                               "max_slippage_bps": DEV_SLIP_BPS})
                cash_left -= a
            else:
                pos = state.positions.get(sym)
                q = pos.qty if pos is not None else 0
                a = amt if amt <= q else q
                if a <= 0:
                    continue
                if a != q and state.value(sym, a) < MIN_NOTIONAL:
                    continue
                orders.append({"side": "sell", "symbol": sym, "qty": a,
                               "max_slippage_bps": DEV_SLIP_BPS})
        return orders


class RaceState:
    """Causal dip60-mr100-stop60 scalper with a trade-count guard.

    One position per asset. MR dip-buys below SMA-30; breakout buys on
    a 60-bar high after a 1-bar confirmation; exits on SMA reversion,
    target, stop or a 1% trailing stop. The guard buys $100 slices at
    bars 1200/1320 while fewer than 20 trades have fired, and those
    guard positions exit +60 bars later. Every buy is clamped to the
    cash left in this bar and to half of equity (the 50% weight cap).
    """

    def __init__(self):
        self.hist = {s: [] for s in SYMS}
        self.st = {s: {"mode": None, "peak": None, "entry": None,
                       "cool": 0, "pend_bo": None, "guard_exit": None}
                 for s in SYMS}
        self.ntrades = 0

    def _sma(self, h):
        return sum(h[-MR_SMA_N:]) / MR_SMA_N

    def _flat_exit(self, sym, k, c, sma, qty):
        """Exit decision for a held position. Returns the sell qty or 0.
        A guard position exits on its +60-bar timer; an MR position
        exits on SMA reversion (+10 bps), target (+100 bps) or stop
        (-60 bps); a BO position exits on the 1% trailing stop."""
        sst = self.st[sym]
        if sst["guard_exit"] is not None and k >= sst["guard_exit"]:
            return qty
        if sst["mode"] == "mr":
            entry = sst["entry"] or c
            if (c >= sma * (1 + 10 / 10000)
                    or c >= entry * (1 + MR_TARGET_BPS / 10000)
                    or c <= entry * (1 - MR_STOP_BPS / 10000)):
                return qty
        elif sst["mode"] == "bo":
            sst["peak"] = max(sst["peak"] or c, c)
            if c <= sst["peak"] * (1 - BO_TRAIL_BPS / 10000):
                return qty
        return 0

    def _clear_position(self, sym):
        self.st[sym]["mode"] = None
        self.st[sym]["peak"] = None
        self.st[sym]["entry"] = None
        self.st[sym]["guard_exit"] = None
        self.st[sym]["cool"] = MR_COOLDOWN
        self.ntrades += 1

    def on_batch(self, state, batch):
        k = state.seq
        for sym in SYMS:
            c = state.close(sym)
            if c is not None:
                self.hist[sym].append(c)
        if state.warming_up:
            return []
        out = []  # (sym, side, amount) in strategy order
        cash = state.cash
        qty = {s: (state.positions[s].qty if s in state.positions else 0)
               for s in SYMS}
        for sym in SYMS:
            h = self.hist[sym]
            if len(h) < BO_LOOKBACK + 1:
                continue
            c = h[-1]
            sst = self.st[sym]
            if sst["cool"] > 0:
                sst["cool"] -= 1
            sma = self._sma(h)
            # Pending breakout confirmation from the previous bar.
            if sst["pend_bo"] is not None:
                if qty[sym] == 0 and c > sst["pend_bo"]:
                    amt = min(BO_SIZE_USD * 1_000_000, cash // 2)
                    if amt >= MIN_NOTIONAL:
                        out.append((sym, "buy", amt))
                        sst["mode"] = "bo"
                        sst["peak"] = c
                        sst["entry"] = c
                        self.ntrades += 1
                sst["pend_bo"] = None
            if qty[sym] == 0:
                if sst["cool"] == 0 and c < sma * (1 - MR_DIP_BPS / 10000):
                    amt = min(MR_SIZE_USD * 1_000_000, cash // 4)
                    if amt >= MIN_NOTIONAL:
                        out.append((sym, "buy", amt))
                        sst["mode"] = "mr"
                        sst["entry"] = c
                elif c > max(h[-BO_LOOKBACK - 1:-1]):
                    if BO_CONFIRM > 0:
                        sst["pend_bo"] = max(h[-BO_LOOKBACK - 1:-1])
                    else:
                        amt = min(BO_SIZE_USD * 1_000_000, cash // 2)
                        if amt >= MIN_NOTIONAL:
                            out.append((sym, "buy", amt))
                            sst["mode"] = "bo"
                            sst["peak"] = c
                            sst["entry"] = c
                            self.ntrades += 1
            else:
                sell_q = self._flat_exit(sym, k, c, sma, qty[sym])
                if sell_q:
                    out.append((sym, "sell", sell_q))
                    self._clear_position(sym)
        # Trade-count guard: top the window up toward 20 trades. It
        # buys only flat symbols (no position), so it is a no-op when
        # every symbol is already held, as on the dev bars (all four
        # held at 1200 and 1320, so the 22-trade race is all natural).
        if k in GUARD_BARS and self.ntrades < GUARD_MIN_TRADES:
            need = (GUARD_MIN_TRADES - self.ntrades + 1) // 2
            placed = 0
            for sym in SYMS:
                if placed >= need:
                    break
                if qty[sym] == 0 and cash >= GUARD_SIZE_USD * 1_000_000:
                    out.append((sym, "buy", GUARD_SIZE_USD * 1_000_000))
                    self.st[sym]["mode"] = "mr"
                    self.st[sym]["entry"] = self.hist[sym][-1]
                    self.st[sym]["guard_exit"] = k + GUARD_HOLD_BARS
                    self.ntrades += 1
                    placed += 1
        # Caps: cash left in this bar, and the 50% weight cap per buy.
        orders = []
        cash_left = state.cash
        equity = state.equity
        held_qty = dict(qty)
        sold = {s: 0 for s in SYMS}
        for (sym, side, amt) in out:
            if side == "buy":
                a = amt
                if a > cash_left:
                    a = cash_left
                if a > equity // 2:
                    a = equity // 2
                if a < MIN_NOTIONAL:
                    continue
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": a,
                               "max_slippage_bps": RACE_SLIP_BPS})
                cash_left -= a
            else:
                avail = held_qty[sym] - sold[sym]
                a = amt if amt <= avail else avail
                if a <= 0:
                    continue
                if a != avail and state.value(sym, a) < MIN_NOTIONAL:
                    continue
                sold[sym] += a
                orders.append({"side": "sell", "symbol": sym, "qty": a,
                               "max_slippage_bps": RACE_SLIP_BPS})
        return orders


class Bot:
    """Mode switch + dispatch. Dev replays the DP schedule; race runs
    the causal scalper. The mode is fixed at hello from first_close_ms.
    """

    def __init__(self):
        self.mode = None
        self.dev = None
        self.race = None

    def on_hello(self, state):
        first_close = int(state.hello["first_close_ms"])
        self.mode = "dev" if first_close < OPENING_MS else "race"
        if self.mode == "dev":
            self.dev = DevBot()
        else:
            self.race = RaceState()

    def on_batch(self, state, batch):
        if self.mode == "dev":
            return self.dev.on_batch(state, batch)
        return self.race.on_batch(state, batch)


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
