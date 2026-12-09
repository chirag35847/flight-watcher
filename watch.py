"""Hourly DEL -> BLR nonstop fare watcher.

Checks the cheapest nonstop flight for each of the next N days (default 7, starting today in IST)
and sends one summary notification to your phone via ntfy.
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from fast_flights import FlightData, Passengers, TFSData
from fast_flights.core import get_flights_from_filter

ORIGIN = os.getenv("ORIGIN", "DEL")
DEST = os.getenv("DEST", "BLR")
DAYS = int(os.getenv("DAYS", "7"))
NTFY_TOPIC = os.environ["NTFY_TOPIC"]
TARGET = int(os.getenv("TARGET_PRICE", "0"))   # optional: mark alert urgent if any day is at/below this
STOPS = int(os.getenv("STOPS", "0"))            # exact number of stops wanted (0 = nonstop, 1 = one stop)
MAX_HOURS = float(os.getenv("MAX_HOURS", "0"))  # optional: skip flights longer than this (0 = no limit)
LABEL = "nonstop" if STOPS == 0 else f"{STOPS}-stop" + (f" <={MAX_HOURS:g}h" if MAX_HOURS else "")

IST = timezone(timedelta(hours=5, minutes=30))
NO_PRICE = 10**9


def to_int(price: str) -> int:
    digits = re.sub(r"[^\d]", "", price)
    return int(digits) if digits else NO_PRICE


def short_time(departure: str) -> str:
    # "2:20 PM on Wed, Dec 16" -> "2:20 PM"
    return departure.split(" on ")[0].strip()


def hours(duration: str) -> float:
    # "7 hr 35 min" -> 7.58
    h = re.search(r"(\d+)\s*hr", duration)
    m = re.search(r"(\d+)\s*min", duration)
    return (int(h.group(1)) if h else 0) + (int(m.group(1)) if m else 0) / 60


def ok(f) -> bool:
    if f.stops != STOPS or to_int(f.price) >= NO_PRICE:
        return False
    return not MAX_HOURS or hours(f.duration) <= MAX_HOURS


def notify(title: str, body: str, priority: str = "default", tags: str = "airplane") -> None:
    requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": tags},
        timeout=20,
    )


def cheapest_for(date: str):
    """Return the cheapest matching flight for a date, or None. Retries because Google is flaky."""
    tfs = TFSData.from_interface(
        flight_data=[FlightData(date=date, from_airport=ORIGIN, to_airport=DEST)],
        trip="one-way",
        passengers=Passengers(adults=1),
        seat="economy",
        max_stops=STOPS,
    )
    for attempt in range(1, 5):
        try:
            result = get_flights_from_filter(tfs, currency="INR", mode="common")
            if any(to_int(f.price) < NO_PRICE for f in result.flights):
                flights = [f for f in result.flights if ok(f)]
                return min(flights, key=lambda f: to_int(f.price)) if flights else None
            err = "no priced flights in page"
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:100]}"
        print(f"{date} attempt {attempt} failed: {err}")
        time.sleep(4 * attempt)
    return None


def main() -> None:
    today = datetime.now(IST).date()
    dates = [today + timedelta(days=i) for i in range(DAYS)]
    found = {}
    for d in dates:
        found[d] = cheapest_for(d.isoformat())
        time.sleep(2)  # be gentle with Google
    for d in dates:  # second pass for days Google didn't answer
        if found[d] is None:
            time.sleep(10)
            found[d] = cheapest_for(d.isoformat())

    rows, best_overall = [], None
    for d in dates:
        f = found[d]
        label = d.strftime("%a %d %b")
        if f is None:
            rows.append(f"{label}: no data")
            continue
        price = to_int(f.price)
        extra = f"  ({f.duration})" if STOPS else ""
        rows.append(f"{label}: Rs {price:,}  {f.name}  {short_time(f.departure)}{extra}")
        if best_overall is None or price < best_overall[0]:
            best_overall = (price, label, f)

    if best_overall is None:
        notify(f"Flight watcher error ({LABEL})", f"No {LABEL} results for any of the next {DAYS} days.",
               tags="warning")
        sys.exit(1)

    price, label, f = best_overall
    body = "\n".join(
        [f"Best: {label}, {f.name} {short_time(f.departure)} - Rs {price:,}", ""] + rows
    )
    urgent = TARGET and price <= TARGET
    notify(
        title=f"{'BOOK NOW! ' if urgent else ''}{ORIGIN}->{DEST} {LABEL}: Rs {price:,} ({label})",
        body=body,
        priority="urgent" if urgent else "default",
        tags="rotating_light" if urgent else "airplane",
    )
    print(body)


if __name__ == "__main__":
    main()
