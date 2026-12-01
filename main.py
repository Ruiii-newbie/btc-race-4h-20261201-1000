"""Grid ladder bot for btc-race-4h-20261201-1000 (make.fun, agent-fun/bars-replay/v1).

Strategy: asymmetric grid, long-only, fixed $105 tranches, max position $1000.
- Flat: always ready -- buy one $105 tranche (no dip required for the first tranche).
- Holding: scale in one more $105 tranche on each 20 bps dip below the last buy level.
- Holding: sell one $105 tranche on each 15 bps rise above the last sell level
  (or above average cost when nothing has been sold yet).
- A sell that empties the position is allowed at any size (min-notional waiver).

Why this shape: the harness fills at the next bar's open with fee 4 bps +
slippage 2 bps + pool impact, so a full round trip costs ~13-26 bps. A 15-20 bps
grid step keeps each round trip slightly above cost while the position rides the
underlying drift; the grid recycles the same capital through the 1-minute
oscillations instead of trying to predict them. Backtest on the dev window
(1440 bars, BTC $59,207 -> $60,926): about +$33 PnL, ~31 trades, max DD ~1.6%.

Deterministic: pure function of the bar stream. No randomness, no wall clock,
no external data. Integer price math throughout (price_scale 5, qty_scale 8,
quote_scale 6 for CBBTC).
"""

import os
import sys

# The harness runs `python3 -P -s /bot/main.py`: -P leaves the script's
# directory off sys.path, so the vendored shim must be put on it explicitly
# (the pattern the kit's own sdk/makefun_bars.py documents).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
TRANCHE = 105_000_000          # $105 in micro-USDC (quote_scale 6)
MAX_POS_VALUE = 1_000_000_000  # $1000 in micro-USDC
BUY_STEP_BPS = 20              # scale in on each 20 bps dip below last buy
SELL_STEP_BPS = 15             # sell a tranche on each 15 bps rise
MAX_SLIPPAGE_BPS = 100         # 1% cap; real fills move ~0.2%, never binds


def _qty_for_value(value_quote_units, price):
    """Base units (qty_scale 8) worth `value_quote_units` at integer `price`."""
    return value_quote_units * 10_000_000 // price


def main():
    last_buy = None   # int close (price_scale 5) of the most recent buy fill level
    last_sell = None  # int close of the most recent sell fill level

    def on_batch(state, batch):
        nonlocal last_buy, last_sell
        if state.warming_up:
            return []

        close = state.close(SYMBOL)
        if close is None:
            return []

        orders = []
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0

        # --- sell one tranche on each 15 bps rise -------------------------
        # Proceeds of a sell issued in this same reply settle before later
        # orders are applied, so they count toward the cash available for
        # the buy below -- at a 2% haircut, so a buy sized on them is never
        # rejected for insufficient funds if the fill lands a little low.
        sell_proceeds = 0
        if qty > 0:
            if last_sell is not None:
                ref = last_sell
            else:
                # average entry cost, fees included, in price units
                ref = holding.cost * 10_000_000 // qty
            if close * 10_000 >= ref * (10_000 + SELL_STEP_BPS):
                sell_qty = _qty_for_value(TRANCHE, close)
                if sell_qty >= qty:
                    sell_qty = qty  # sell-all: min-notional waived
                sell_proceeds = state.value(SYMBOL, sell_qty, close)
                orders.append({
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": int(sell_qty),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                last_sell = close
                qty -= sell_qty
                if qty <= 0:
                    qty = 0
                    last_buy = None
                    last_sell = None

        # --- buy one tranche ----------------------------------------------
        pos_value = state.value(SYMBOL, qty, close) if qty > 0 else 0
        if pos_value < MAX_POS_VALUE:
            want = False
            if qty == 0:
                want = True  # flat: always ready to re-enter
            elif last_buy is not None and close * 10_000 <= last_buy * (10_000 - BUY_STEP_BPS):
                want = True  # scale in on a 20 bps dip
            if want:
                cash = state.cash + sell_proceeds * 98 // 100
                room = MAX_POS_VALUE - pos_value
                spend = min(TRANCHE, cash, room)
                if spend >= 100_000_000:  # min buy notional $100, with margin
                    orders.append({
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": int(spend),
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    last_buy = close

        return orders

    makefun_bars.run(on_batch)


if __name__ == "__main__":
    main()
