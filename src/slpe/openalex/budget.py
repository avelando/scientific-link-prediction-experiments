"""Conservative, shared authorization of OpenAlex requests."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import unquote

from slpe.openalex.client import OpenAlexError

OFFICIAL_API = "https://api.openalex.org"
ENTITIES = frozenset({
    "works", "authors", "sources", "institutions", "topics", "concepts", "publishers",
    "funders", "domains", "fields", "subfields", "keywords", "locations",
})
FREE_ACCOUNT_MAX = Decimal(1)


class BudgetStop(OpenAlexError):
    """The request lacks safe authorization against the current budget."""


def money(value):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and amount >= 0:
            return amount
    except InvalidOperation:
        pass
    raise BudgetStop("OpenAlex did not provide verifiable usage or pricing")


@dataclass(frozen=True)
class Budget:
    run_usd: str | None = None
    daily_usd: str | None = None
    request_limit: int | None = None
    free_only: bool = True
    free_tier_usd: str = "1"
    max_concurrency: int = 1

    def __post_init__(self):
        for value in (self.run_usd, self.daily_usd, self.free_tier_usd):
            if value is not None:
                money(value)
        if self.request_limit is not None and self.request_limit < 1:
            raise ValueError("request_limit must be positive")
        if type(self.free_only) is not bool:
            raise ValueError("free_only must be true or false")
        if type(self.max_concurrency) is not int or self.max_concurrency != 1:
            raise ValueError("Acquisition uses one request at a time; set max_concurrency to 1")
        if not self.free_only and (self.run_usd is None or self.daily_usd is None):
            raise ValueError("Paid mode requires explicit run and daily spending limits")


def operation(path, params):
    """Classify only the documented URL query shapes supported by this client."""
    from urllib.parse import urlsplit

    decoded = unquote(path)
    root, sep, tail = decoded.partition("/")
    if path == "rate-limit" and not (params.keys() - {"api_key", "mailto"}):
        return "free"
    if root not in ENTITIES or params.keys() - {
        "api_key", "mailto", "select", "filter", "group_by", "per_page", "per-page", "page",
        "sort", "cursor", "sample", "seed", "search", "rerank", "include_pulled",
    }:
        raise BudgetStop("OpenAlex operation has no supported price classification")
    # Reference rows of one work. Its price is not documented, so it is reserved at the
    # list price, an upper bound over the free singleton.
    if root == "works" and re.fullmatch(r"W[0-9]+/references", tail):
        if params.keys() <= {"api_key", "mailto"}:
            return "list"
        raise BudgetStop("The references endpoint takes no query options")
    if sep:
        identifier = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:-]*", tail)
        doi = root == "works" and re.match(r"^(?:https?://doi\.org/|doi:)?10\.\d{4,9}/", tail)
        if (params.keys() <= {"api_key", "mailto", "select"}
                and (identifier or (doi and not urlsplit(tail).query
                                    and not urlsplit(tail).fragment and ".." not in tail))):
            return "free"
        raise BudgetStop("Unrecognized OpenAlex singleton")
    filters = str(params.get("filter", ""))
    if any(re.search(rf"(?:^|,)\s*{field}:", filters, re.IGNORECASE)
           for field in ("to_updated_date", "from_updated_date", "to_created_date", "from_created_date")):
        raise BudgetStop("Subscription-only OpenAlex sync filters are outside this workflow")
    if "updated_date" in str(params.get("sort", "")) or "created_date" in str(params.get("sort", "")):
        raise BudgetStop("Subscription-only OpenAlex sort is outside this workflow")
    if params.get("rerank") not in (None, False, "false", 0, "0"):
        raise BudgetStop("OpenAlex reranking requires a separate pricing workflow")
    if ".search" in filters.lower() or params.get("search"):
        return "search"
    return "list"


class SharedBudget:
    """Serialize attempts and reserve costs under one ledger per OS user."""

    def __init__(self, policy, location=None):
        self.policy = policy
        self.location = Path(location) if location else Path.home() / ".slpe" / "openalex.sqlite"
        self.attempts = 0
        self.reserved = Decimal(0)

    @contextmanager
    def authorize(self, client, path, params):
        kind = operation(path, params)
        if kind == "free":
            # Nested live quota lookups inherit the outer operation's process lock.
            self.reserve(client, path, Decimal(0))
            yield
            return
        self.location.parent.mkdir(parents=True, exist_ok=True)
        # Keep a separate lock DB so a reservation can be durably committed
        # before sending the metered request, including on process failure.
        with closing(sqlite3.connect(str(self.location) + ".lock", timeout=15)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise BudgetStop("Another OpenAlex command is using the shared budget") from None
            terms = client.budget_snapshot()
            price = money(terms.get("endpoint_costs_usd", {}).get(kind))
            if price <= 0:
                raise BudgetStop("No verifiable positive price for a metered OpenAlex operation")
            used = money(terms.get("daily_used_usd"))
            remaining = money(terms.get("daily_remaining_usd"))
            daily_budget = money(terms.get("daily_budget_usd"))
            if self.policy.free_only and (
                money(terms.get("prepaid_balance_usd")) != 0
                or daily_budget > min(money(self.policy.free_tier_usd), FREE_ACCOUNT_MAX)
            ):
                raise BudgetStop("Free-only mode needs a verifiable free budget without prepaid balance")
            if price > remaining:
                raise BudgetStop("OpenAlex daily budget is exhausted")
            with closing(sqlite3.connect(self.location)) as ledger, ledger:
                ledger.execute("""CREATE TABLE IF NOT EXISTS reserved (
                    day TEXT PRIMARY KEY, amount TEXT NOT NULL, cap TEXT
                )""")
                day = datetime.now(timezone.utc).date().isoformat()
                row = ledger.execute("SELECT amount,cap FROM reserved WHERE day=?", (day,)).fetchone()
                previous = money(row[0]) if row else Decimal(0)
                if self.policy.free_only and previous + price > daily_budget:
                    raise BudgetStop("Local reservations reached the verified free budget")
                caps = [money(x) for x in (self.policy.daily_usd, row[1] if row else None)
                        if x is not None]
                if self.policy.free_only:
                    caps.append(Decimal("0.80"))
                cap = min(caps) if caps else None
                if cap is not None and max(previous, used) + price > cap:
                    raise BudgetStop("Shared daily spending limit reached")
                self.reserve(client, path, price)
                ledger.execute(
                    "INSERT OR REPLACE INTO reserved VALUES (?,?,?)",
                    (day, str(previous + price), str(cap) if cap is not None else None)
                )
            yield

    def reserve(self, client, path, price):
        if self.policy.request_limit is not None and self.attempts >= self.policy.request_limit:
            raise BudgetStop("Configured request limit reached")
        if self.policy.run_usd is not None and self.reserved + price > money(self.policy.run_usd):
            raise BudgetStop("Configured execution budget reached")
        self.attempts += 1
        self.reserved += price
        if client.on_reservation is not None:
            client.on_reservation(path, price)
