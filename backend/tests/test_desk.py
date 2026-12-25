"""Handover to people, refunds and tickets."""

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError

from app.api.deps import Container
from app.worker.runner import Runner
from simulator.main import Fault
from tests.conftest import Chat, Shop, User, login, make_shop


@pytest.fixture
async def fresh(client: httpx.AsyncClient, simulator: FastAPI, worker: Runner) -> Shop:
    """Refund tests change orders, so each gets its own shop."""
    return await make_shop(client, simulator, worker, ["returns-policy.md"])


async def request_refund(client: httpx.AsyncClient, worker: Runner, user: User) -> Chat:
    c = Chat(client, worker, user)
    reply = await c.say("I want a refund for order NW-1042")
    assert "for review" in reply["content"], reply
    return c


async def approvals(client: httpx.AsyncClient, user: User) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await client.get("/approvals", headers=user.headers)).json()[
        "items"
    ]
    return items


async def make_due(container: Container) -> None:
    async with container.database.global_tx() as db:
        await db.run("UPDATE jobs SET run_after = now() WHERE status = 'queued'")


async def test_s3_refund_needs_a_person(
    client: httpx.AsyncClient, worker: Runner, fresh: Shop, simulator: FastAPI
) -> None:
    c = await request_refund(client, worker, fresh.jordan)
    order = simulator.state.store.accounts[fresh.slug]["orders"]["NW-1042"]
    [a] = await approvals(client, fresh.org.manager)
    assert (a["status"], a["amount_minor"]) == ("pending", 12500)  # items, calculated by code
    assert order["refunded_minor"] == 0

    path = f"/approvals/{a['id']}"
    assert (await client.get(path, headers=fresh.org.agent.headers)).json()["order"]["available"]
    r = await client.post(f"{path}/approve", headers=fresh.org.agent.headers, json={})
    assert (r.status_code, r.json()["code"]) == (403, "above_limit")
    assert (
        await client.post(f"{path}/approve", headers=fresh.org.admin.headers, json={})
    ).status_code == 403

    results = await asyncio.gather(
        *(
            client.post(f"{path}/approve", headers=fresh.org.manager.headers, json={})
            for _ in range(5)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409, 409]
    await worker.drain()
    [a] = await approvals(client, fresh.org.manager)
    assert a["status"] == "executed" and a["external_ref"].startswith("RF-")
    assert order["refunded_minor"] == 12500
    assert "was issued" in (await c.messages())[-1]["content"]
    r = await client.get(f"/audit?resource_id={a['id']}", headers=fresh.org.admin.headers)
    assert {x["action"] for x in r.json()["items"]} >= {
        "refund.requested", "refund.approved", "refund.executed",
    }  # fmt: skip


@pytest.mark.parametrize("mode", ["timeout", "crash"])
async def test_refund_with_lost_answer_is_paid_once(
    client: httpx.AsyncClient, worker: Runner, fresh: Shop, simulator: FastAPI,
    worker_container: Container, mode: Any,
) -> None:  # fmt: skip
    await request_refund(client, worker, fresh.jordan)
    [a] = await approvals(client, fresh.org.manager)
    await client.post(f"/approvals/{a['id']}/approve", headers=fresh.org.manager.headers, json={})

    # Lose the answer to the refund itself: let the two reads before it pass.
    orders: Any = worker_container.enterprise.orders
    original = orders.create_refund

    async def lose_answer(*args: Any) -> Any:
        simulator.state.store.faults.append(Fault(system="orders", mode=mode, account=fresh.slug))
        return await original(*args)

    orders.create_refund = lose_answer
    try:
        await worker.drain()
    finally:
        orders.create_refund = original
    account = simulator.state.store.accounts[fresh.slug]
    assert len(account["refunds"]) == 1  # it did happen, but we do not know
    assert (await approvals(client, fresh.org.manager))[0]["status"] == "executing"
    await make_due(worker_container)
    await worker.drain()
    assert (await approvals(client, fresh.org.manager))[0]["status"] == "executed"
    assert len(account["refunds"]) == 1 and account["orders"]["NW-1042"]["refunded_minor"] == 12500


async def test_refund_fails_if_the_order_changed_and_can_be_retried(
    client: httpx.AsyncClient, worker: Runner, fresh: Shop, simulator: FastAPI
) -> None:
    await request_refund(client, worker, fresh.jordan)
    [a] = await approvals(client, fresh.org.manager)
    items = simulator.state.store.accounts[fresh.slug]["orders"]["NW-1042"]["items"]
    items[0]["refunded"] = True
    await client.post(f"/approvals/{a['id']}/approve", headers=fresh.org.manager.headers, json={})
    await worker.drain()
    [a] = await approvals(client, fresh.org.manager)
    assert (a["status"], a["failure_code"]) == ("failed", "already_refunded")
    assert (
        await client.post(f"/approvals/{a['id']}/retry", headers=fresh.org.agent.headers)
    ).status_code == 403
    items[0]["refunded"] = False
    assert (
        await client.post(f"/approvals/{a['id']}/retry", headers=fresh.org.manager.headers)
    ).status_code == 200
    await worker.drain()
    assert (await approvals(client, fresh.org.manager))[0]["status"] == "executed"


async def test_refund_rules(
    client: httpx.AsyncClient, worker: Runner, fresh: Shop, worker_container: Container
) -> None:
    c = await request_refund(client, worker, fresh.jordan)
    again = await c.say("I want a refund for order NW-1042")
    assert "for review" in again["content"]
    assert len(await approvals(client, fresh.org.manager)) == 1  # one open request per order

    body = {
        "conversation_id": c.id,
        "order_number": "NW-1040",
        "item_ids": ["I-1"],
        "reason": "late",
    }
    r = await client.post("/approvals", headers=fresh.org.manager.headers, json=body)
    assert r.status_code == 201, r.text
    own = r.json()["id"]
    r = await client.post(f"/approvals/{own}/approve", headers=fresh.org.manager.headers, json={})
    assert (r.status_code, r.json()["code"]) == (403, "own_request")
    stolen = {**body, "order_number": "NW-1050"}  # belongs to another customer
    assert (
        await client.post("/approvals", headers=fresh.org.manager.headers, json=stolen)
    ).status_code == 404

    # The database refuses both, even if the application had a bug.
    async with worker_container.database.tenant_tx(__import__("uuid").UUID(fresh.org.id)) as db:
        for change in ("status = 'approved'", "status = 'executed'"):
            with pytest.raises(IntegrityError):
                async with db.conn.begin_nested():
                    await db.run(f"UPDATE approvals SET {change} WHERE id = :i", i=own)
        with pytest.raises(IntegrityError):
            async with db.conn.begin_nested():
                await db.run(
                    "UPDATE approvals SET status = 'approved', decided_at = now(),"
                    " decided_by = requested_by WHERE id = :i",
                    i=own,
                )
        await db.run(
            "UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE id = :i", i=own
        )
    r = await client.post(
        f"/approvals/{own}/reject", headers=fresh.org.agent.headers, json={"reason": "too late"}
    )
    assert r.json()["code"] == "approval_expired"


async def test_handoff_claim_reply_resolve_and_reopen(
    client: httpx.AsyncClient, worker: Runner, shop: Shop
) -> None:
    c = Chat(client, worker, shop.jane)
    await c.say("I want to speak to a human")
    queue = (await client.get("/escalations", headers=shop.org.agent.headers)).json()["items"]
    e = next(x for x in queue if x["conversation_id"] == c.id)
    assert "speak to a human" in e["summary"]
    path = f"/conversations/{c.id}"
    r = await client.post(
        f"{path}/messages", headers=shop.org.agent.headers, json={"content": "Hi"}
    )
    assert r.json()["code"] == "not_assigned"
    results = await asyncio.gather(
        *(
            client.post(f"/escalations/{e['id']}/claim", headers=u.headers)
            for u in (shop.org.agent, shop.org.manager, shop.org.admin)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409]
    loser = next(r for r in results if r.status_code == 409)
    assert "already taken by" in loser.json()["title"]
    winner = (shop.org.agent, shop.org.manager, shop.org.admin)[
        [r.status_code for r in results].index(200)
    ]

    await client.post(f"{path}/notes", headers=winner.headers, json={"content": "SECRET-NOTE"})
    await client.post(
        f"{path}/messages", headers=winner.headers, json={"content": "Hi, how can I help?"}
    )
    last = await c.say("My tent leaks")
    assert last["author"] == "customer"  # the AI stays silent
    assert "SECRET-NOTE" not in str(await c.messages()) + str(await c.detail(shop.jane))
    assert (await client.get(f"{path}/notes", headers=shop.jane.headers)).status_code == 403

    r = await client.post(
        f"{path}/resolve", headers=winner.headers, json={"note": "Sent a new tent"}
    )
    assert r.status_code == 204, r.text
    r = await client.post(f"{path}/feedback", headers=shop.jane.headers, json={"rating": 5})
    assert r.status_code == 204
    detail = await c.detail(shop.org.agent)
    assert (detail["status"], detail["rating"]) == ("resolved", 5)
    reply = await c.say("How long is standard shipping?")
    assert reply["author"] == "ai" and "3 to 5" in reply["content"]
    assert (await c.detail(shop.org.agent))["reopened_count"] == 1


async def test_ai_never_replies_after_a_takeover_mid_turn(
    client: httpx.AsyncClient, worker: Runner, shop: Shop, worker_container: Container
) -> None:
    c = Chat(client, worker, shop.jane)
    await c.say("Hello")
    llm: Any = worker_container.llm
    llm.delay_s = 0.4
    try:
        await c.say("How long is express shipping?", run=False)
        turn = asyncio.create_task(worker.drain())
        await asyncio.sleep(0.6)
        r = await client.post(
            f"/conversations/{c.id}/assign", headers=shop.org.manager.headers,
            json={"user_id": shop.org.agent.id},
        )  # fmt: skip
        assert r.status_code == 204
        await turn
    finally:
        llm.delay_s = 0
    assert (await c.messages())[-1]["author"] == "customer"
    assert (await c.trace(shop.org.agent))[-1]["status"] == "discarded"
    r = await client.post(f"/conversations/{c.id}/return-to-ai", headers=shop.org.agent.headers)
    assert r.status_code == 204
    assert (await c.say("How long is express shipping?"))["author"] == "ai"


async def test_angry_priority_customer(
    client: httpx.AsyncClient, worker: Runner, shop: Shop
) -> None:
    sam = Chat(client, worker, shop.sam)
    await sam.say("What are the details of my profile?")  # links the CRM record, and so the tier
    await sam.say("This is unacceptable, my boots are falling apart")
    assert (await sam.detail(shop.org.agent))["escalation"]["priority"] == "high"
    jane = Chat(client, worker, shop.jane)
    await jane.say("This is terrible")
    assert (await jane.detail(shop.org.agent))["status"] == "ai_active"
    await jane.say("Your service is awful")
    assert (await jane.detail(shop.org.agent))["escalation"][
        "reason_code"
    ] == "high_priority_complaint"


async def test_ticket_lifecycle_and_sync(
    client: httpx.AsyncClient,
    worker: Runner,
    shop: Shop,
    simulator: FastAPI,
    worker_container: Container,
) -> None:
    simulator.state.store.faults.append(
        Fault(system="ticketing", mode="error", count=2, account=shop.slug)
    )
    c = Chat(client, worker, shop.jane)
    await c.say("Hello")
    staff = shop.org.agent.headers
    body = {"conversation_id": c.id, "subject": "Leaking tent", "description": "Leaks at the seam"}
    r = await client.post("/tickets", headers=staff, json=body)
    assert r.status_code == 201, r.text
    path = f"/tickets/{r.json()['id']}"
    await worker.drain()
    assert (await client.get(path, headers=staff)).json()["sync_status"] == "pending"
    for _ in range(3):
        await make_due(worker_container)
        await worker.drain()
    t = (await client.get(path, headers=staff)).json()
    assert t["sync_status"] == "synced"

    async def patch(**change: Any) -> httpx.Response:
        return await client.patch(path, headers=staff, json=change)

    assert (await patch(version=t["version"], status="closed")).json()[
        "code"
    ] == "invalid_transition"
    r = await patch(version=t["version"], status="in_progress", assigned_to=shop.org.agent.id)
    assert r.json()["status"] == "in_progress"
    assert (await patch(version=t["version"], priority="low")).json()["code"] == "stale_ticket"
    await client.post(f"{path}/comments", headers=staff, json={"text": "INTERNAL-COMMENT"})
    await worker.drain()
    external = simulator.state.store.accounts[shop.slug]["tickets"][t["external_ref"]]
    assert external["status"] == "in_progress"
    mine = await client.get(path, headers=shop.jane.headers)
    assert mine.status_code == 200 and "INTERNAL-COMMENT" not in mine.text
    assert (await client.get(path, headers=shop.jordan.headers)).status_code == 404


async def test_customer_context_and_search(
    client: httpx.AsyncClient, worker: Runner, shop: Shop, simulator: FastAPI
) -> None:
    c = Chat(client, worker, shop.jordan)
    await c.say("Do you sell zebra-striped hammocks?")
    staff = shop.org.agent.headers
    detail = await c.detail(shop.org.agent)
    r = await client.get(f"/customers/{detail['customer_id']}/context", headers=staff)
    assert len(r.json()["orders"]["data"]) == 4 and r.json()["profile"]["available"]
    simulator.state.store.faults.append(Fault(system="orders", mode="error", account=shop.slug))
    r = await client.get(f"/customers/{detail['customer_id']}/context", headers=staff)
    assert (
        r.json()["orders"] == {"available": False, "data": None}
        and r.json()["profile"]["available"]
    )
    found = (await client.get("/conversations?q=hammocks", headers=staff)).json()["items"]
    assert [x["id"] for x in found] == [c.id]
    mine = (await client.get("/conversations?q=hammocks", headers=shop.jane.headers)).json()[
        "items"
    ]
    assert mine == []


async def test_agent_outside_the_workspace_sees_nothing(
    client: httpx.AsyncClient, worker: Runner, shop: Shop
) -> None:
    c = Chat(client, worker, shop.jordan)
    await c.say("I want to talk to a human")
    agent, admin = shop.org.agent, shop.org.admin
    member = f"/workspaces/{shop.org.workspace}/members/{agent.id}"
    assert (await client.delete(member, headers=admin.headers)).status_code == 204
    try:
        assert (
            await client.get(f"/conversations/{c.id}", headers=agent.headers)
        ).status_code == 404
        for path in ("/conversations", "/escalations", "/tickets", "/approvals"):
            assert (await client.get(path, headers=agent.headers)).json()["items"] == []
    finally:
        assert (await client.put(member, headers=admin.headers)).status_code == 204
    assert await login(client, shop.slug, agent.email)
