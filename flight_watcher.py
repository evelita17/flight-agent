#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import smtplib
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = BASE_DIR / ".state"
LOG_DIR = BASE_DIR / "logs"


@dataclass(frozen=True)
class WatchCriteria:
    departure_id: str = "AUS"
    arrival_id: str = "PUJ"
    outbound_date: str = "2026-07-03"
    return_date: str = "2026-07-08"
    adults: int = 2
    children: int = 2
    child_ages: tuple[int, int] = (4, 5)
    max_stops: int = 1
    max_layover_minutes: int = 180
    ignore_layover_time: bool = False
    outbound_depart_before_hour: int = 12
    return_arrive_by_hour: int = 22
    currency: str = "USD"
    max_total_price: int = 3000


@dataclass(frozen=True)
class FlightMatch:
    price: int | None
    airline_summary: str
    outbound_departure: str
    outbound_arrival: str
    return_departure: str
    return_arrival: str
    outbound_stops: int
    return_stops: int
    outbound_layovers: list[int]
    return_layovers: list[int]
    booking_url: str
    raw: dict[str, Any]

    @property
    def fingerprint(self) -> str:
        stable = {
            "price": self.price,
            "airline_summary": self.airline_summary,
            "outbound_departure": self.outbound_departure,
            "outbound_arrival": self.outbound_arrival,
            "return_departure": self.return_departure,
            "return_arrival": self.return_arrival,
        }
        payload = json.dumps(stable, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(LOG_DIR / "flight-watcher.log")]
    if os.getenv("FLIGHT_WATCHER_LOG_TO_STDOUT", "1") != "0":
        handlers.insert(0, logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a whole number, got: {value}") from exc


def env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_int_tuple(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return tuple(int(part.strip()) for part in value.split(",") if part.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a comma-separated list of whole numbers.") from exc


def load_criteria() -> WatchCriteria:
    return WatchCriteria(
        departure_id=env_str("DEPARTURE_ID", "AUS"),
        arrival_id=env_str("ARRIVAL_ID", "PUJ"),
        outbound_date=env_str("OUTBOUND_DATE", "2026-07-03"),
        return_date=env_str("RETURN_DATE", "2026-07-08"),
        adults=env_int("ADULTS", 2),
        children=env_int("CHILDREN", 2),
        child_ages=env_int_tuple("CHILD_AGES", (4, 5)),
        max_stops=env_int("MAX_STOPS", 1),
        max_layover_minutes=env_int("MAX_LAYOVER_MINUTES", 180),
        max_total_price=env_int("MAX_TOTAL_PRICE", 3000),
        ignore_layover_time=env_bool("IGNORE_LAYOVER_TIME"),
        outbound_depart_before_hour=env_int("OUTBOUND_DEPART_BEFORE_HOUR", 12),
        return_arrive_by_hour=env_int("RETURN_ARRIVE_BY_HOUR", 22),
        currency=env_str("CURRENCY", "USD"),
    )


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p", "%b %d %I:%M %p"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


def price_as_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        digits = "".join(ch for ch in value if ch.isdigit())
        return int(digits) if digits else None
    return None


def collect_flights(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for key in ("best_flights", "other_flights"):
        group = payload.get(key) or []
        if isinstance(group, list):
            results.extend(item for item in group if isinstance(item, dict))
    return results


def flight_time(segment: dict[str, Any], airport_key: str) -> str:
    airport = segment.get(airport_key) or {}
    return str(airport.get("time") or "")


def layover_minutes(itinerary: dict[str, Any]) -> list[int]:
    layovers = itinerary.get("layovers") or []
    minutes: list[int] = []
    for layover in layovers:
        if isinstance(layover, dict) and isinstance(layover.get("duration"), int):
            minutes.append(layover["duration"])
    return minutes


def stops(itinerary: dict[str, Any]) -> int:
    flights = itinerary.get("flights") or []
    if not isinstance(flights, list):
        return 99
    return max(0, len(flights) - 1)


def first_departure(itinerary: dict[str, Any]) -> str:
    flights = itinerary.get("flights") or []
    if not flights:
        return ""
    return flight_time(flights[0], "departure_airport")


def final_arrival(itinerary: dict[str, Any]) -> str:
    flights = itinerary.get("flights") or []
    if not flights:
        return ""
    return flight_time(flights[-1], "arrival_airport")


def airline_summary(itinerary: dict[str, Any]) -> str:
    names: list[str] = []
    for segment in itinerary.get("flights") or []:
        airline = segment.get("airline")
        number = segment.get("flight_number")
        if airline and number:
            names.append(f"{airline} {number}")
        elif airline:
            names.append(str(airline))
    return ", ".join(names) or "Unknown airline"


def is_outbound_candidate(itinerary: dict[str, Any], criteria: WatchCriteria) -> bool:
    if stops(itinerary) > criteria.max_stops:
        return False
    if not criteria.ignore_layover_time and any(
        duration > criteria.max_layover_minutes for duration in layover_minutes(itinerary)
    ):
        return False
    departure = parse_time(first_departure(itinerary))
    return bool(departure and departure.hour < criteria.outbound_depart_before_hour)


def is_return_candidate(itinerary: dict[str, Any], criteria: WatchCriteria) -> bool:
    if stops(itinerary) > criteria.max_stops:
        return False
    if not criteria.ignore_layover_time and any(
        duration > criteria.max_layover_minutes for duration in layover_minutes(itinerary)
    ):
        return False
    arrival = parse_time(final_arrival(itinerary))
    return bool(arrival and arrival.hour < criteria.return_arrive_by_hour)


def is_price_within_limit(price: int | None, criteria: WatchCriteria) -> bool:
    return price is not None and price <= criteria.max_total_price


class SerpApiFlightsClient:
    endpoint = "https://serpapi.com/search.json"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    @staticmethod
    def handle_payload(payload: dict[str, Any]) -> dict[str, Any]:
        error = payload.get("error")
        if not error:
            return payload
        if "hasn't returned any results" in str(error):
            logging.info("Google Flights returned no results for this filtered query.")
            return {"best_flights": [], "other_flights": [], "search_metadata": payload.get("search_metadata", {})}
        raise RuntimeError(f"SerpApi error: {error}")

    def get_payload(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = requests.get(self.endpoint, params=params, timeout=45)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(
                "Could not reach SerpApi. Check your internet connection and try again."
            ) from None
        return self.handle_payload(response.json())

    def base_params(self, criteria: WatchCriteria) -> dict[str, Any]:
        params: dict[str, Any] = {
            "engine": "google_flights",
            "api_key": self.api_key,
            "type": "1",
            "departure_id": criteria.departure_id,
            "arrival_id": criteria.arrival_id,
            "outbound_date": criteria.outbound_date,
            "return_date": criteria.return_date,
            "adults": criteria.adults,
            "children": criteria.children,
            "currency": criteria.currency,
            "hl": "en",
            "gl": "us",
            "sort_by": "2",
            "stops": "2",
            "max_price": str(criteria.max_total_price),
            "outbound_times": f"0,{criteria.outbound_depart_before_hour - 1}",
            "return_times": f"0,23,0,{criteria.return_arrive_by_hour - 1}",
        }
        if not criteria.ignore_layover_time:
            params["layover_duration"] = f"0,{criteria.max_layover_minutes}"
        if os.getenv("SERPAPI_NO_CACHE", "0") == "1":
            params["no_cache"] = "true"
        return params

    def search_round_trip(self, criteria: WatchCriteria) -> dict[str, Any]:
        params = self.base_params(criteria)
        return self.get_payload(params)

    def search_returns(self, criteria: WatchCriteria, departure_token: str) -> dict[str, Any]:
        params = self.base_params(criteria)
        params["departure_token"] = departure_token
        return self.get_payload(params)


def find_matches(payload: dict[str, Any], criteria: WatchCriteria) -> list[FlightMatch]:
    booking_url = (
        payload.get("search_metadata", {}).get("google_flights_url")
        or "https://www.google.com/travel/flights"
    )
    candidates = collect_flights(payload)
    matches: list[FlightMatch] = []

    for item in candidates:
        # SerpApi commonly returns a complete round trip in one item, with
        # departure_token present for deeper return searches in some modes.
        outbound = item
        return_options = item.get("return_flights") or item.get("returning_flights") or []
        if not return_options:
            continue

        if not is_outbound_candidate(outbound, criteria):
            continue

        for ret in return_options:
            if not isinstance(ret, dict) or not is_return_candidate(ret, criteria):
                continue
            matches.append(
                FlightMatch(
                    price=price_as_int(item.get("price") or ret.get("price")),
                    airline_summary=f"Outbound: {airline_summary(outbound)} | Return: {airline_summary(ret)}",
                    outbound_departure=first_departure(outbound),
                    outbound_arrival=final_arrival(outbound),
                    return_departure=first_departure(ret),
                    return_arrival=final_arrival(ret),
                    outbound_stops=stops(outbound),
                    return_stops=stops(ret),
                    outbound_layovers=layover_minutes(outbound),
                    return_layovers=layover_minutes(ret),
                    booking_url=booking_url,
                    raw={"outbound": outbound, "return": ret},
                )
            )

    matches = [match for match in matches if is_price_within_limit(match.price, criteria)]
    matches.sort(key=lambda match: match.price if match.price is not None else 10**9)
    return matches


def find_round_trip_matches(
    client: SerpApiFlightsClient,
    initial_payload: dict[str, Any],
    criteria: WatchCriteria,
    max_outbound_checks: int = 10,
) -> list[FlightMatch]:
    outbound_candidates = [
        item
        for item in collect_flights(initial_payload)
        if is_outbound_candidate(item, criteria) and item.get("departure_token")
    ]
    outbound_candidates.sort(key=lambda item: price_as_int(item.get("price")) or 10**9)

    matches: list[FlightMatch] = []
    for outbound in outbound_candidates[:max_outbound_checks]:
        return_payload = client.search_returns(criteria, str(outbound["departure_token"]))
        booking_url = (
            return_payload.get("search_metadata", {}).get("google_flights_url")
            or initial_payload.get("search_metadata", {}).get("google_flights_url")
            or "https://www.google.com/travel/flights"
        )
        return_candidates = [
            item for item in collect_flights(return_payload) if is_return_candidate(item, criteria)
        ]
        for ret in return_candidates:
            price = price_as_int(ret.get("price") or outbound.get("price"))
            if not is_price_within_limit(price, criteria):
                continue
            matches.append(
                FlightMatch(
                    price=price,
                    airline_summary=f"Outbound: {airline_summary(outbound)} | Return: {airline_summary(ret)}",
                    outbound_departure=first_departure(outbound),
                    outbound_arrival=final_arrival(outbound),
                    return_departure=first_departure(ret),
                    return_arrival=final_arrival(ret),
                    outbound_stops=stops(outbound),
                    return_stops=stops(ret),
                    outbound_layovers=layover_minutes(outbound),
                    return_layovers=layover_minutes(ret),
                    booking_url=booking_url,
                    raw={"outbound": outbound, "return": ret},
                )
            )

    # If the provider ever returns complete round trips in the initial response,
    # this fallback keeps the watcher useful without allowing partial itineraries
    # that lack a return leg.
    if not outbound_candidates:
        matches.extend(find_matches(initial_payload, criteria))

    matches.sort(key=lambda match: match.price if match.price is not None else 10**9)
    return matches


def load_sent_fingerprints() -> set[str]:
    path = STATE_DIR / "sent_flights.json"
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text()))
    except (json.JSONDecodeError, OSError):
        logging.warning("Could not read sent alert state; continuing with empty state.")
        return set()


def save_sent_fingerprints(fingerprints: set[str]) -> None:
    STATE_DIR.mkdir(exist_ok=True)
    path = STATE_DIR / "sent_flights.json"
    path.write_text(json.dumps(sorted(fingerprints), indent=2))


def render_email(criteria: WatchCriteria, matches: list[FlightMatch]) -> tuple[str, str]:
    best_price = matches[0].price
    price_text = f"${best_price}" if best_price is not None else "price available"
    subject = f"Flight deal found: AUS to PUJ for {price_text}"

    lines = [
        "A flight matching your Punta Cana criteria was found.",
        "",
        f"Trip: {criteria.departure_id} to {criteria.arrival_id}",
        f"Dates: {criteria.outbound_date} to {criteria.return_date}",
        f"Travelers: {criteria.adults} adults, {criteria.children} kids ages {', '.join(map(str, criteria.child_ages))}",
        f"Maximum total price: ${criteria.max_total_price}",
        "",
    ]
    for index, match in enumerate(matches[:5], start=1):
        price = f"${match.price}" if match.price is not None else "Not listed"
        lines.extend(
            [
                f"Option {index}",
                f"Price: {price}",
                f"Flights: {match.airline_summary}",
                f"Outbound: {match.outbound_departure} -> {match.outbound_arrival}",
                f"Return: {match.return_departure} -> {match.return_arrival}",
                f"Stops: outbound {match.outbound_stops}, return {match.return_stops}",
                f"Layovers: outbound {match.outbound_layovers or [0]} min, return {match.return_layovers or [0]} min",
                "",
            ]
        )
    lines.extend(["Book/search here:", matches[0].booking_url])
    return subject, "\n".join(lines)


def render_no_results_email(criteria: WatchCriteria) -> tuple[str, str]:
    subject = "No matching AUS to PUJ flights found"
    body = "\n".join(
        [
            "No flights matching your Punta Cana criteria were found during this check.",
            "",
            f"Trip: {criteria.departure_id} to {criteria.arrival_id}",
            f"Dates: {criteria.outbound_date} to {criteria.return_date}",
            f"Travelers: {criteria.adults} adults, {criteria.children} kids ages {', '.join(map(str, criteria.child_ages))}",
            f"Maximum total price: ${criteria.max_total_price}",
            f"Stops: {criteria.max_stops} or fewer each way",
            "Maximum layover: ignored" if criteria.ignore_layover_time else f"Maximum layover: {criteria.max_layover_minutes} minutes",
            "Outbound: morning departure",
            "Return: arrival before 10:00 PM",
            "",
            "The watcher will check again on the next scheduled run.",
        ]
    )
    return subject, body


def send_gmail_email(subject: str, body: str) -> None:
    username = require_env("GMAIL_ADDRESS")
    password = require_env("GMAIL_APP_PASSWORD")
    recipient = require_env("ALERT_TO")

    message = EmailMessage()
    message["From"] = username
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
        smtp.starttls()
        try:
            smtp.login(username, password)
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError(
                "Gmail rejected the login. Use a Gmail App Password in "
                "GMAIL_APP_PASSWORD, not your normal Gmail password. "
                "Google requires 2-Step Verification before you can create one."
            ) from exc
        smtp.send_message(message)


def run_check(criteria: WatchCriteria, dry_run: bool = False) -> int:
    client = SerpApiFlightsClient(require_env("SERPAPI_API_KEY"))
    logging.info("Checking flights from %s to %s.", criteria.departure_id, criteria.arrival_id)
    payload = client.search_round_trip(criteria)
    matches = find_round_trip_matches(client, payload, criteria)
    if not matches:
        logging.info("No matching flights found.")
        subject, body = render_no_results_email(criteria)
        if dry_run:
            print(subject)
            print()
            print(body)
        else:
            send_gmail_email(subject, body)
            logging.info("Sent no-results email to %s.", require_env("ALERT_TO"))
        return 0

    logging.info("Found %s matching flights. Cheapest: %s", len(matches), matches[0].price)
    sent: set[str] = set()
    if dry_run:
        new_matches = matches
    else:
        repeat_matches = os.getenv("ALERT_REPEAT_MATCHES", "0") == "1"
        sent = load_sent_fingerprints()
        new_matches = [match for match in matches if repeat_matches or match.fingerprint not in sent]

    if not new_matches:
        logging.info("All matching flights were already emailed.")
        return len(matches)

    subject, body = render_email(criteria, new_matches)
    if dry_run:
        print(subject)
        print()
        print(body)
        logging.info("Dry run: not marking matches as emailed.")
    else:
        send_gmail_email(subject, body)
        logging.info("Sent alert email to %s.", require_env("ALERT_TO"))

        sent.update(match.fingerprint for match in new_matches)
        save_sent_fingerprints(sent)
    return len(matches)


def main() -> int:
    parser = argparse.ArgumentParser(description="Watch AUS to PUJ flights and send email alerts.")
    parser.add_argument("--once", action="store_true", help="Run one check and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Print email instead of sending it.")
    parser.add_argument("--interval-minutes", type=int, default=30, help="Continuous check interval.")
    args = parser.parse_args()

    load_dotenv(BASE_DIR / ".env")
    setup_logging()
    criteria = load_criteria()

    if args.once:
        run_check(criteria, dry_run=args.dry_run)
        return 0

    interval_seconds = max(5, args.interval_minutes) * 60
    logging.info("Starting continuous watcher; checking every %s minutes.", args.interval_minutes)
    while True:
        try:
            run_check(criteria, dry_run=args.dry_run)
        except Exception:
            logging.exception("Flight check failed.")
        time.sleep(interval_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
