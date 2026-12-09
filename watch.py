"""Hourly DEL -> BLR nonstop fare watcher. Sends the cheapest fare to your phone via ntfy."""
import os
import re
import sys

import requests
from fast_flights import FlightData, Passengers, TFSData
from fast_flights.core import get_flights_from_filter

ORIGIN = os.getenv("ORIGIN", "DEL")
DEST = os.getenv("DEST", "BLR")
DATE = os.getenv("DATE", "2026-12-16")
NTFY_TOPIC = os.environ["NTFY_TOPIC"]          # set as a GitHub secret
TARGET = int(os.getenv("TARGET_PRICE", "0"))   # optional: mark alert urgent below this


def to_int(price: str) -> int:
    digits = re.sub(r"[^\d]", "", price)
    return int(digits) if digits else 10**9


def notify(title: str, body: str, priority: str = "default", tags: str = "airplane") -> None:
    requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": tags},
        timeout=20,
    )


def main() -> None:
    tfs = TFSData.from_interface(
        flight_data=[FlightData(date=DATE, from_airport=ORIGIN, to_airport=DEST)],
        trip="one-way",
        passengers=Passengers(adults=1),
        seat="economy",
        max_stops=0,  # nonstop only
    )
    try:
        result = get_flights_from_filter(tfs, currency="INR", mode="common")
    except Exception as e:  # Google blocked us or page format changed
        import traceback
        traceback.print_exc()
        notify("Flight watcher error", f"{type(e).__name__}: {str(e)[:200]}", tags="warning")
        sys.exit(1)

    flights = [f for f in result.flights if f.stops == 0 and to_int(f.price) < 10**9]
    if not flights:
        notify(f"{ORIGIN}->{DEST} {DATE}", "No nonstop fares found this hour.", tags="warning")
        return

    flights.sort(key=lambda f: to_int(f.price))
    best = flights[0]
    cheapest = to_int(best.price)

    lines = [f"Cheapest nonstop: Rs {cheapest:,}",
             f"{best.name}  {best.departure} -> {best.arrival}  ({best.duration})",
             f"Google says prices are: {result.current_price}",
             "",
             "Next cheapest:"]
    for f in flights[1:4]:
        lines.append(f"Rs {to_int(f.price):,}  {f.name}  {f.departure}")

    urgent = TARGET and cheapest <= TARGET
    notify(
        title=f"{'BOOK NOW! ' if urgent else ''}{ORIGIN}->{DEST} {DATE}: Rs {cheapest:,}",
        body="\n".join(lines),
        priority="urgent" if urgent else "default",
        tags="rotating_light" if urgent else "airplane",
    )
    print("\n".join(lines))


if __name__ == "__main__":
    main()
