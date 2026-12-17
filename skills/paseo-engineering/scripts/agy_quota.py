"""Pure projection of one AGY usage snapshot. No reservations or persistence."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction


GROUPS = {"Gemini Models": "gemini", "Claude and GPT models": "3p"}
WINDOWS = {"weekly": timedelta(days=7), "5h": timedelta(hours=5)}
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def budget(group, buckets, now):
    windows = {}
    active = {}
    for bucket in buckets:
        window = bucket["window"]
        if window not in WINDOWS or window in windows or bucket["id"] != f"{group}-{window}":
            raise ValueError
        disabled = bucket.get("disabled", False)
        if type(disabled) is not bool:
            raise ValueError
        if disabled:
            windows[window] = "disabled"
            continue
        fraction = bucket["remaining_fraction"]
        if type(fraction) in (int, float):
            fraction = Decimal(str(fraction))
        if not isinstance(fraction, Decimal) or not fraction.is_finite() or not 0 <= fraction <= 1:
            raise ValueError
        stamp = bucket["reset_time"]
        reset = datetime.strptime(stamp, UTC_FORMAT).replace(tzinfo=timezone.utc)
        if stamp != reset.strftime(UTC_FORMAT) or not timedelta(0) < reset - now <= WINDOWS[window]:
            raise ValueError
        windows[window] = [fraction, stamp]
        active[window] = (fraction, reset)

    if windows.keys() != WINDOWS.keys() or not active:
        raise ValueError
    result = {"windows": windows}
    remaining = min(value for value, _ in active.values())
    if "weekly" in active:
        weekly, reset = active["weekly"]
        tick = timedelta(microseconds=1)
        time_left = Fraction((reset - now) // tick, WINDOWS["weekly"] // tick)
        result["week_elapsed"] = round(float(1 - time_left), 4)
        # Protect the group when consumption leads linear pace by over 10 points.
        if time_left > Fraction(weekly) + Fraction(1, 10):
            result["ahead"] = True

    if remaining == 0:
        tier = "cooldown"
        until = max(reset for value, reset in active.values() if value == 0)
        result["until"] = until.strftime(UTC_FORMAT)
    elif remaining < Decimal("0.05"):
        tier = "queue"
    elif remaining < Decimal("0.15"):
        tier = "reserve"
    elif remaining < Decimal("0.30") or result.get("ahead"):
        tier = "serial"
    elif remaining < Decimal("0.60"):
        tier = "steady"
    else:
        tier = "normal"
    result["tier"] = tier
    return result


def quotas(doc, now):
    command = doc["command"]
    if doc["status"] != "SUCCESS" or command["name"] != "usage":
        raise ValueError
    groups = {}
    for row in command["data"]["groups"]:
        key = GROUPS[row["name"]]
        if key in groups:
            raise ValueError
        try:
            groups[key] = budget(key, row["buckets"], now)
        except (ValueError, TypeError, KeyError, OverflowError):
            groups[key] = {"tier": "unknown"}
    if groups.keys() != set(GROUPS.values()):
        raise ValueError
    return groups
