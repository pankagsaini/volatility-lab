"""Scenario capital proxy shared by minute backtests and historical archive replay."""
import math


def finite_nonnegative(value, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be finite and non-negative") from exc
    if isinstance(value, bool) or not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return number


def _validated(legs):
    result = []
    for leg in legs:
        strike = finite_nonnegative(leg["strike"], "Strike")
        price = finite_nonnegative(leg["entry"], "Premium")
        size = finite_nonnegative(leg["quantity"], "Quantity")
        side = leg["side"]
        if (leg["kind"] not in ("CE", "PE") or isinstance(side, bool) or side not in (-1, 1)
                or not strike or not size or not size.is_integer() or not price):
            raise ValueError("Invalid option, strike, premium, side or quantity")
        result.append(dict(leg, strike=strike, entry=price, quantity=int(size)))
    if not result:
        raise ValueError("Empty option basket")
    return result


def expiration_loss_bound(legs):
    """Maximum loss before costs on one underlying and expiry, including spot zero and the call tail."""
    legs = _validated(legs)
    if sum(x["side"] * x["quantity"] for x in legs if x["kind"] == "CE") < 0:
        return math.inf
    losses = [0.0]
    for spot in {0.0, *(x["strike"] for x in legs)}:
        def loss(x):
            intrinsic = max(0.0, spot - x["strike"] if x["kind"] == "CE" else x["strike"] - spot)
            return x["side"] * x["quantity"] * (x["entry"] - intrinsic)
        losses.append(math.fsum(loss(x) for x in legs))
    return max(losses)


def estimate_exchange_margin(
    legs, spot_price, symbol='NIFTY', *, short_option_floor_rate=0.05,
    exposure_add_rate=0.02, spread_floor_rate=0.015,
):
    """Return a scenario capital proxy; default rates are hypotheses, not exchange margin rules."""
    rates = tuple(finite_nonnegative(rate, 'Margin proxy rate') for rate in (
        short_option_floor_rate, exposure_add_rate, spread_floor_rate
    ))
    legs = _validated(legs)
    if symbol not in ("NIFTY", "BANKNIFTY", "SENSEX", "MIDCPNIFTY", "FINNIFTY"):
        raise ValueError("Unknown margin proxy index")
    if not finite_nonnegative(spot_price, "Spot"):
        raise ValueError('Spot and margin proxy rates must be finite and non-negative')
    short_option_floor_rate, exposure_add_rate, spread_floor_rate = rates
    spot_price = float(spot_price)
    psr = 0.08 if symbol == 'NIFTY' else 0.10
    shifts = [-0.15, -psr, -psr / 2.0, 0.0, psr / 2.0, psr, 0.15]
    test_spots = {spot_price * (1.0 + s) for s in shifts} | {float(leg['strike']) for leg in legs}
    net_credit = sum(-leg['side'] * float(leg['entry']) * int(leg['quantity']) for leg in legs)
    worst_loss = 0.0
    for s_px in test_spots:
        payoff = 0.0
        for leg in legs:
            intr = max(s_px - float(leg['strike']), 0.0) if leg['kind'] == 'CE' else max(float(leg['strike']) - s_px, 0.0)
            payoff += leg['side'] * intr * int(leg['quantity'])
        loss = max(0.0, -(payoff + net_credit))
        if loss > worst_loss:
            worst_loss = loss
    net_calls = sum(leg['side'] * int(leg['quantity']) for leg in legs if leg['kind'] == 'CE')
    net_puts = sum(leg['side'] * int(leg['quantity']) for leg in legs if leg['kind'] == 'PE')
    short_qty = max(
        sum(int(leg['quantity']) for leg in legs if leg['kind'] == 'CE' and leg['side'] < 0),
        sum(int(leg['quantity']) for leg in legs if leg['kind'] == 'PE' and leg['side'] < 0),
        0,
    )
    if net_calls < 0 or net_puts < 0:
        # Calibration defaults only; actual clearing requirements are not calculated here.
        som_floor = float(short_option_floor_rate) * spot_price * short_qty
        exposure_add = float(exposure_add_rate) * spot_price * short_qty
        return float(max(worst_loss + exposure_add, som_floor))
    if short_qty == 0:
        # Pure long option structure: capital required is the net entry debit paid
        return float(max(0.0, -net_credit))
    # Calibration default only; actual clearing requirements are not calculated here.
    spread_floor = float(spread_floor_rate) * spot_price * short_qty
    return float(max(worst_loss, spread_floor))
