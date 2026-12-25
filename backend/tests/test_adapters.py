"""One contract for every implementation of the enterprise adapters."""

import httpx
import pytest
from fastapi import FastAPI

from app.adapters.enterprise import (
    CircuitBreaker,
    Enterprise,
    NotFound,
    OutcomeUnknown,
    Rejected,
    Unavailable,
    build_enterprise,
)
from app.core.config import Settings
from simulator.main import Fault

ACCOUNT = "northwind"


def fail(simulator: FastAPI, system: str, mode: str, count: int = 1) -> None:
    simulator.state.store.faults.append(Fault(system=system, mode=mode, count=count))  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def reset(simulator: FastAPI, enterprise: Enterprise) -> None:
    simulator.state.store.faults.clear()
    for system in (enterprise.crm, enterprise.orders, enterprise.ticketing):
        system.breaker.failures = 0  # type: ignore[attr-defined]


async def test_reads(enterprise: Enterprise) -> None:
    found = await enterprise.crm.find_customer(ACCOUNT, "JORDAN@example.com")
    assert (await enterprise.crm.get_profile(ACCOUNT, found.ref)).name == "Jordan Reyes"
    assert (await enterprise.crm.get_subscription(ACCOUNT, found.ref)).plan == "Summit Club"
    orders = await enterprise.orders.list_orders(ACCOUNT, found.ref)
    assert orders[0].number == "NW-1043" and all(o.customer_ref == found.ref for o in orders)
    for call in (
        enterprise.crm.find_customer(ACCOUNT, "nobody@example.com"),
        enterprise.orders.get_order(ACCOUNT, "NW-0"),
        enterprise.orders.get_order("contoso", "NW-1040"),  # another company's order
        enterprise.orders.get_refund(ACCOUNT, "unknown-key"),
        enterprise.ticketing.get(ACCOUNT, "EXT-0"),
    ):
        with pytest.raises(NotFound):
            await call


async def test_failures_say_whether_something_happened(
    simulator: FastAPI, enterprise: Enterprise
) -> None:
    for mode in ("error", "crash", "timeout"):
        fail(simulator, "orders", mode)
        with pytest.raises(Unavailable):
            await enterprise.orders.get_order(ACCOUNT, "NW-1040")
    fail(simulator, "orders", "error")
    with pytest.raises(Unavailable):
        await enterprise.orders.create_refund(ACCOUNT, "NW-1060", "key-000001", 21900, ["I-1"])
    for mode in ("crash", "timeout"):
        fail(simulator, "ticketing", mode)
        with pytest.raises(OutcomeUnknown):
            await enterprise.ticketing.create(ACCOUNT, f"key-{mode}-1", {"subject": "x"})
        ref = await enterprise.ticketing.create(ACCOUNT, f"key-{mode}-1", {"subject": "x"})
        assert await enterprise.ticketing.create(ACCOUNT, f"key-{mode}-1", {"subject": "x"}) == ref


async def test_refund_rules_and_idempotency(enterprise: Enterprise) -> None:
    orders = enterprise.orders
    with pytest.raises(Rejected, match="amount_too_high"):
        await orders.create_refund(ACCOUNT, "NW-1061", "key-too-high", 99999, ["I-1"])
    first = await orders.create_refund(ACCOUNT, "NW-1061", "key-000002", 27900, ["I-1"])
    assert await orders.create_refund(ACCOUNT, "NW-1061", "key-000002", 27900, ["I-1"]) == first
    assert await orders.get_refund(ACCOUNT, "key-000002") == first
    with pytest.raises(Rejected, match="already_refunded"):
        await orders.create_refund(ACCOUNT, "NW-1061", "key-000003", 100, ["I-1"])


async def test_tickets(enterprise: Enterprise) -> None:
    ref = await enterprise.ticketing.create(ACCOUNT, "key-ticket-9", {"subject": "a"})
    await enterprise.ticketing.update(ACCOUNT, ref, {"status": "resolved"})
    assert (await enterprise.ticketing.get(ACCOUNT, ref))["status"] == "resolved"


async def test_circuit_breaker_and_bad_key(
    simulator: FastAPI, enterprise: Enterprise, settings: Settings
) -> None:
    fail(simulator, "crm", "error", 5)
    for _ in range(5):
        with pytest.raises(Unavailable, match="unavailable"):
            await enterprise.crm.get_profile(ACCOUNT, "C-100")
    with pytest.raises(Unavailable, match="circuit open"):
        await enterprise.crm.get_profile(ACCOUNT, "C-100")
    breaker = CircuitBreaker("x", threshold=1, cooldown_s=0)
    breaker.record(False)
    breaker.check()  # the pause is over, so one call may try
    wrong = build_enterprise(
        settings.model_copy(update={"enterprise_api_key": "wrong"}),
        httpx.ASGITransport(app=simulator),
    )
    with pytest.raises(Rejected, match="bad_key"):
        await wrong.crm.get_profile(ACCOUNT, "C-100")
