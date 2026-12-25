"""CRM, order and ticketing systems behind typed interfaces.

The only implementation talks to the simulator in `simulator/`. A real vendor needs a new class
that passes the same contract tests (`tests/test_adapters.py`).
"""

import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol

import httpx
import structlog
from prometheus_client import Counter, Gauge, Histogram
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.context import current_correlation_id

log = structlog.get_logger()
CALLS = Counter("adapter_calls_total", "Calls to external systems", ["system", "result"])
SECONDS = Histogram("adapter_call_seconds", "External call duration", ["system"])
BREAKER = Gauge("adapter_circuit_open", "1 while calls are blocked", ["system"])


class AdapterError(Exception):
    pass


class NotFound(AdapterError):
    pass


class Rejected(AdapterError):
    def __init__(self, code: str, message: str = "The request was refused") -> None:
        super().__init__(code)
        self.code, self.message = code, message


class Unavailable(AdapterError):
    """Nothing happened. Safe to try again."""


class OutcomeUnknown(AdapterError):
    """A write may or may not have happened. Look it up before trying again."""


class _Data(BaseModel):
    model_config = ConfigDict(extra="ignore")


class CustomerProfile(_Data):
    ref: str
    name: str
    email: str
    phone: str | None = None
    tier: Literal["standard", "priority"] = "standard"
    customer_since: date | None = None


class Subscription(_Data):
    plan: str
    status: Literal["active", "cancelled", "expired"]
    started_on: date
    renews_on: date | None = None
    ends_on: date | None = None
    price_minor: int
    currency: str


class OrderItem(_Data):
    id: str
    name: str
    quantity: int
    unit_price_minor: int
    final_sale: bool = False
    refunded: bool = False


class Order(_Data):
    number: str
    customer_ref: str
    status: Literal["processing", "in_transit", "delivered", "cancelled", "lost"]
    placed_on: date
    estimated_delivery: date | None = None
    delivered_on: date | None = None
    carrier: str | None = None
    tracking_number: str | None = None
    items: list[OrderItem]
    shipping_minor: int
    total_minor: int
    refunded_minor: int = 0
    currency: str


class Refund(_Data):
    reference: str
    order_number: str
    amount_minor: int
    currency: str


class CRMAdapter(Protocol):
    async def find_customer(self, account: str, email: str) -> CustomerProfile: ...
    async def get_profile(self, account: str, ref: str) -> CustomerProfile: ...
    async def get_subscription(self, account: str, ref: str) -> Subscription: ...


class OrderAdapter(Protocol):
    async def get_order(self, account: str, number: str) -> Order: ...
    async def list_orders(self, account: str, customer_ref: str) -> list[Order]: ...
    async def create_refund(
        self, account: str, number: str, key: str, amount_minor: int, item_ids: list[str]
    ) -> Refund: ...
    async def get_refund(self, account: str, key: str) -> Refund: ...


class TicketingAdapter(Protocol):
    async def create(self, account: str, key: str, fields: dict[str, Any]) -> str: ...
    async def update(self, account: str, ref: str, fields: dict[str, Any]) -> None: ...
    async def get(self, account: str, ref: str) -> dict[str, Any]: ...


@dataclass
class CircuitBreaker:
    """After repeated failures, fail at once for a while instead of making every customer wait."""

    system: str
    threshold: int = 5
    cooldown_s: float = 20
    failures: int = 0
    opened_at: float = 0

    def check(self) -> None:
        if self.failures >= self.threshold:
            if time.monotonic() - self.opened_at < self.cooldown_s:
                raise Unavailable("circuit open")
            # Let one call through. A failure closes the door again.
            self.failures = self.threshold - 1

    def record(self, ok: bool) -> None:
        self.failures = 0 if ok else self.failures + 1
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()
        BREAKER.labels(self.system).set(int(self.failures >= self.threshold))


class HttpSystem:
    def __init__(
        self, settings: Settings, system: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.system = system
        self.breaker = CircuitBreaker(system)
        self.http = httpx.AsyncClient(
            base_url=f"{settings.enterprise_url}/{system}",
            timeout=settings.enterprise_timeout_s,
            follow_redirects=False,
            transport=transport,
            headers={"Authorization": f"Bearer {settings.enterprise_api_key}"},
        )

    async def call(
        self,
        account: str,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        key: str | None = None,
    ) -> Any:
        self.breaker.check()
        write = method != "GET"
        headers = {"X-Account": account, "X-Request-ID": str(current_correlation_id())}
        if key:
            headers["Idempotency-Key"] = key
        started = time.perf_counter()
        try:
            response = await self.http.request(
                method, path, json=json, params=params, headers=headers
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            self._failed("unreachable")
            raise Unavailable("unreachable") from exc
        except httpx.HTTPError as exc:
            self._failed("timeout")
            raise (OutcomeUnknown if write else Unavailable)("no answer") from exc
        finally:
            SECONDS.labels(self.system).observe(time.perf_counter() - started)
        if response.status_code == 503:
            self._failed("unavailable")  # refused before doing anything
            raise Unavailable("unavailable")
        if response.status_code >= 500:
            self._failed("error")
            raise (OutcomeUnknown if write else Unavailable)("server error")
        self.breaker.record(True)
        CALLS.labels(self.system, "ok" if response.is_success else "rejected").inc()
        if response.status_code == 404:
            raise NotFound(path)
        if not response.is_success:
            body = response.json() if "json" in response.headers.get("content-type", "") else {}
            raise Rejected(
                str(body.get("code", "rejected")),
                str(body.get("message", "The request was refused")),
            )
        return response.json() if response.content else None

    def _failed(self, result: str) -> None:
        self.breaker.record(False)
        CALLS.labels(self.system, result).inc()
        log.warning("adapter_failed", adapter=self.system, reason=result)


class SimulatedCRM(HttpSystem):
    async def find_customer(self, account: str, email: str) -> CustomerProfile:
        return CustomerProfile(
            **await self.call(account, "GET", "/customers", params={"email": email})
        )

    async def get_profile(self, account: str, ref: str) -> CustomerProfile:
        return CustomerProfile(**await self.call(account, "GET", f"/customers/{ref}"))

    async def get_subscription(self, account: str, ref: str) -> Subscription:
        return Subscription(**await self.call(account, "GET", f"/customers/{ref}/subscription"))


class SimulatedOrders(HttpSystem):
    async def get_order(self, account: str, number: str) -> Order:
        return Order(**await self.call(account, "GET", f"/orders/{number}"))

    async def list_orders(self, account: str, customer_ref: str) -> list[Order]:
        rows = await self.call(account, "GET", "/orders", params={"customer_ref": customer_ref})
        return [Order(**r) for r in rows]

    async def create_refund(
        self, account: str, number: str, key: str, amount_minor: int, item_ids: list[str]
    ) -> Refund:
        body = {"amount_minor": amount_minor, "item_ids": item_ids}
        return Refund(
            **await self.call(account, "POST", f"/orders/{number}/refunds", json=body, key=key)
        )

    async def get_refund(self, account: str, key: str) -> Refund:
        return Refund(**await self.call(account, "GET", f"/refunds/{key}"))


class SimulatedTicketing(HttpSystem):
    async def create(self, account: str, key: str, fields: dict[str, Any]) -> str:
        return str((await self.call(account, "POST", "/tickets", json=fields, key=key))["ref"])

    async def update(self, account: str, ref: str, fields: dict[str, Any]) -> None:
        await self.call(account, "PATCH", f"/tickets/{ref}", json=fields)

    async def get(self, account: str, ref: str) -> dict[str, Any]:
        found: dict[str, Any] = await self.call(account, "GET", f"/tickets/{ref}")
        return found


@dataclass
class Enterprise:
    crm: CRMAdapter
    orders: OrderAdapter
    ticketing: TicketingAdapter


def build_enterprise(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> Enterprise:
    return Enterprise(
        SimulatedCRM(settings, "crm", transport),
        SimulatedOrders(settings, "orders", transport),
        SimulatedTicketing(settings, "ticketing", transport),
    )
