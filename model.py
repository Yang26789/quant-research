"""Small reference ledger for a single synthetic, long-or-flat instrument."""
import hashlib
import json
import random
from statistics import median


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def synthetic(config):
    return list(synthetic_rows(config))


def synthetic_rows(config):
    rng = random.Random(config["seed"])
    length = sum(config[key] for key in ("train_bars", "validation_bars", "test_bars"))
    close = 10_000
    move = 0
    for index in range(length):
        opening = close + int(rng.random() * 21) - 10
        move = (72 * move) // 100 + int(rng.random() * 201) - 100
        close = max(4_000, opening + move)
        yield {"bar": index, "open_cents": opening, "close_cents": close}


def signal(history, end, window):
    return history[end]["close_cents"] - history[end - window]["close_cents"]


def fit(train, window):
    return median(abs(signal(train, end, window)) for end in range(window, len(train)))


def orders_for(bars, start, stop, window, threshold, quantity):
    orders = []
    position = 0
    for index in range(max(start, window + 1), stop):
        # The order for this open uses closes no later than the preceding bar.
        target = quantity if signal(bars, index - 1, window) > threshold else 0
        if target != position:
            orders.append({"signal_bar": bars[index - 1]["bar"], "bar": bars[index]["bar"],
                           "quantity": target - position})
            position = target
    return orders


def integer(name, value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")


def validate_costs(config):
    integer("initial_cash", config["initial_cash"], 1, 10**9)
    integer("quantity", config["quantity"], 1, 10**6)
    for name in ("commission_bps", "slippage_bps"):
        integer(name, config[name], 0, 9999)


def validate_bars(bars, start):
    for expected, bar in enumerate(bars, start):
        if (type(bar) is not dict or type(bar.get("bar")) is not int
                or bar["bar"] != expected):
            raise ValueError("bars must have contiguous, ordered integer IDs")
        for name in ("open_cents", "close_cents"):
            integer(name, bar.get(name), 1, 10**9)


def ledger(bars, orders, config):
    validate_costs(config)
    if not bars:
        raise ValueError("at least one priced bar required")
    integer("first bar", bars[0].get("bar") if isinstance(bars[0], dict) else None, 0, 10**9)
    validate_bars(bars, bars[0]["bar"])
    for order in orders:
        integer("order bar", order["bar"], 1, 10**9)
        integer("signal bar", order["signal_bar"], 0, 10**9)
        integer("order quantity", order["quantity"], -config["quantity"], config["quantity"])
    # Integer, exact microdollars. One cent is 10,000 microdollars.
    scale = 10_000
    initial_cash = config["initial_cash"] * 1_000_000
    cash, position = initial_cash, 0
    fills, equity = [], []
    by_bar = {order["bar"]: order for order in orders}
    if len(by_bar) != len(orders):
        raise ValueError("multiple orders at one open")
    for bar in bars:
        order = by_bar.pop(bar["bar"], None)
        if order:
            quantity = order["quantity"]
            if order["signal_bar"] != bar["bar"] - 1 or not quantity:
                raise ValueError("unexpected order timing or size")
            direction = 1 if quantity > 0 else -1
            price = bar["open_cents"] * (scale + direction * config["slippage_bps"])
            notional = abs(quantity) * price
            fee = (notional * config["commission_bps"] + scale // 2) // scale
            cash -= quantity * price + fee
            position += quantity
            if cash < 0 or not 0 <= position <= config["quantity"]:
                raise ValueError("cash or position constraint")
            fills.append({**order, "fill_price_micro": price, "fee_micro": fee,
                          "slippage_micro": abs(quantity) * bar["open_cents"] * config["slippage_bps"],
                          "cash_micro": cash, "position": position})
        equity.append({"bar": bar["bar"], "cash_micro": cash, "position": position,
                       "equity_micro": cash + position * bar["close_cents"] * scale})
    if by_bar:
        raise ValueError("order outside data")
    return fills, equity


def metrics(fills, equity, config):
    initial = config["initial_cash"] * 1_000_000
    peak, drawdown = initial, 0.0
    levels = [row["equity_micro"] for row in equity]
    for value in levels:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    middle = levels[len(levels) // 2 - 1]
    return {"net_return": (levels[-1] - initial) / initial, "max_drawdown": drawdown,
            "half_pnl_micro": [middle - initial, levels[-1] - middle],
            "end_equity_micro": levels[-1], "fills": len(fills),
            "fee_micro": sum(fill["fee_micro"] for fill in fills),
            "slippage_micro": sum(fill["slippage_micro"] for fill in fills),
            "turnover": sum(abs(fill["quantity"]) * fill["fill_price_micro"]
                            for fill in fills) / initial,
            "end_position": fills[-1]["position"] if fills else 0}


def evaluate(bars, start, stop, window, threshold, config):
    if not 0 <= start < stop <= len(bars):
        raise ValueError("invalid evaluation interval")
    validate_bars(bars[:stop], 0)
    orders = orders_for(bars, start, stop, window, threshold, config["quantity"])
    fills, equity = ledger(bars[start:stop], orders, config)
    return metrics(fills, equity, config), orders, fills, equity
