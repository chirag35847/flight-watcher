"""Hourly DEL -> BLR nonstop fare watcher.

Checks the cheapest nonstop flight for each of the next N days (default 7, starting today in IST)
and sends one summary notification to your phone via ntfy.
"""
import os
import re
import sys
import csv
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


def notify(title: str, body: str, priority: int = 3, click: str = "", tags=None) -> None:
    # JSON publishing so emojis and the rupee sign work in the title.
    payload = {"topic": NTFY_TOPIC, "title": title, "message": body, "priority": priority}
    if tags:
        payload["tags"] = tags
    if click:
        payload["click"] = click
        payload["actions"] = [{"action": "view", "label": "Open Google Flights", "url": click}]
    requests.post("https://ntfy.sh/", json=payload, timeout=20)


def flights_url(date: str) -> str:
    return ("https://www.google.com/travel/flights?hl=en&curr=INR&tfs="
            + make_tfs(date).as_b64().decode("utf-8"))


def make_tfs(date: str):
    return TFSData.from_interface(
        flight_data=[FlightData(date=date, from_airport=ORIGIN, to_airport=DEST)],
        trip="one-way",
        passengers=Passengers(adults=1),
        seat="economy",
        max_stops=STOPS,
    )


HISTORY = os.getenv("HISTORY_FILE", f"history/{'nonstop' if STOPS == 0 else f'{STOPS}stop'}.csv")


def load_last_snapshot() -> dict:
    """Prices from the most recent run: {date_iso: price}."""
    if not os.path.exists(HISTORY):
        return {}
    with open(HISTORY, newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return {}
    last_ts = rows[-1]["checked_at"]
    return {r["date"]: int(r["price"]) for r in rows if r["checked_at"] == last_ts}


def save_snapshot(ts: str, found: dict) -> None:
    os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
    new = not os.path.exists(HISTORY)
    with open(HISTORY, "a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["checked_at", "date", "price", "airline", "departure", "duration"])
        for d, f in found.items():
            if f not in (None, NO_MATCH):
                w.writerow([ts, d.isoformat(), to_int(f.price), f.name, short_time(f.departure), f.duration])


NO_MATCH = "no-match"  # Google answered, but no flight fit the filters


def cheapest_for(date: str):
    """Return the cheapest matching flight for a date, or None. Retries because Google is flaky."""
    tfs = make_tfs(date)
    for attempt in range(1, 5):
        try:
            result = get_flights_from_filter(tfs, currency="INR", mode="common")
            if any(to_int(f.price) < NO_PRICE for f in result.flights):
                flights = [f for f in result.flights if ok(f)]
                return min(flights, key=lambda f: to_int(f.price)) if flights else NO_MATCH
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

    priced = [to_int(f.price) for f in found.values() if f not in (None, NO_MATCH)]
    if not priced:
        notify(f"⚠️ Flight watcher: no {LABEL} results",
               f"Google gave no {LABEL} fares for the next {DAYS} days. Will retry next hour.",
               priority=2)
        sys.exit(1)
    low = min(priced)
    now = datetime.now(IST)
    prev = load_last_snapshot()
    save_snapshot(now.strftime("%Y-%m-%d %H:%M:%S"), found)
    changed = not prev

    def dot(price: int) -> str:
        if price <= low * 1.10:
            return "🟢"
        if price <= low * 1.35:
            return "🟡"
        return "🔴"

    rows, best = [], None
    for d in dates:
        f = found[d]
        day = d.strftime("%a %d")
        if f is None:
            rows.append(f"⚪ {day}  ·  no data")
            continue
        if f == NO_MATCH:
            rows.append(f"⚪ {day}  ·  no {LABEL} flights")
            continue
        price = to_int(f.price)
        dur = f"  ·  {f.duration.replace(' hr', 'h').replace(' min', 'm')}" if STOPS else ""
        move = ""
        old = prev.get(d.isoformat())
        if old is not None and old != price:
            changed = True
            move = f"  {'▲' if price > old else '▼'}₹{abs(price - old):,}"
        elif old is None and prev:
            changed = True
        rows.append(f"{dot(price)} {day}  ·  ₹{price:,}{move}  ·  {f.name} {short_time(f.departure)}{dur}")
        if best is None or price < best[0]:
            best = (price, d, f)

    price, d, f = best
    kind = "Nonstop" if STOPS == 0 else f"1 stop ≤ {MAX_HOURS:g}h" if MAX_HOURS else f"{STOPS} stop"
    urgent = bool(TARGET and price <= TARGET)
    title = f"{'🚨 BOOK NOW · ' if urgent else '✈️ '}{ORIGIN} → {DEST}  ·  {kind}  ·  from ₹{price:,}"
    body = "\n".join(
        [f"🏆 Best: {d.strftime('%a %d %b')}",
         f"     {f.name} · {short_time(f.departure)} · {f.duration}",
         "",
         f"📅 Next {DAYS} days"]
        + rows
        + ["", f"🕐 Checked {now.strftime('%I:%M %p').lstrip('0')} IST"]
    )
    if changed or os.getenv("ALWAYS_NOTIFY") == "1":
        notify(title, body, priority=5 if urgent else 3, click=flights_url(d.isoformat()))
    else:
        print("No price changes since last check; not notifying.")
    print(title)
    print(body)


if __name__ == "__main__":
    main()
