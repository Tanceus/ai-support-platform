"""Numbers in the reports are compared with the records that they come from."""

import httpx
import pytest
from fastapi import FastAPI

from app import seed
from app.api.deps import Container
from app.worker.runner import Runner
from tests.conftest import Chat, make_shop


def values(report: dict[str, object]) -> dict[str, dict[str, object]]:
    return {m["key"]: m for m in report["metrics"]}  # type: ignore[index, attr-defined]


async def test_reports_match_the_records(
    client: httpx.AsyncClient, simulator: FastAPI, worker: Runner
) -> None:
    shop = await make_shop(client, simulator, worker, ["returns-policy.md"])
    boss = shop.org.manager.headers

    async def report(name: str, extra: str = "") -> dict[str, dict[str, object]]:
        r = await client.get(f"/analytics/{name}{extra}", headers=boss)
        assert r.status_code == 200, r.text
        return values(r.json())

    empty = await report("business")
    assert empty["automation_rate"]["value"] is None  # no data is not zero

    done = Chat(client, worker, shop.jordan)  # solved by the AI
    await done.say("How many days do I have to return an item?")
    await client.post(f"/conversations/{done.id}/finish", headers=shop.jordan.headers)
    await client.post(
        f"/conversations/{done.id}/feedback", headers=shop.jordan.headers, json={"rating": 5}
    )
    human = Chat(client, worker, shop.jane)  # solved by a person
    await human.say("I want to speak to a human")
    detail = await human.detail(shop.org.agent)
    agent = shop.org.agent.headers
    await client.post(f"/escalations/{detail['escalation']['id']}/claim", headers=agent)
    await client.post(
        f"/conversations/{human.id}/messages", headers=agent, json={"content": "Hello"}
    )
    await client.post(f"/conversations/{human.id}/resolve", headers=agent, json={"note": "ok"})
    await client.post(
        f"/conversations/{human.id}/feedback", headers=shop.jane.headers, json={"rating": 2}
    )
    open_one = Chat(client, worker, shop.sam)
    await open_one.say("Do you sell kayaks?")

    b = await report("business")
    assert (b["resolution_rate"]["value"], b["resolution_rate"]["sample_size"]) == (1, 2)
    assert b["automation_rate"]["value"] == 0.5 and b["human_rate"]["value"] == 0.5
    assert b["escalation_rate"]["value"] == pytest.approx(1 / 3)
    assert (b["csat"]["value"], b["csat"]["sample_size"]) == (0.5, 2)
    # An unknown cost is shown as unknown, and never as a measurement.
    assert (b["cost_per_conversation"]["value"], b["cost_per_conversation"]["kind"]) == (
        None, "estimated",
    )  # fmt: skip
    o = await report("operations")
    assert (o["conversations_started"]["value"], o["conversations_ended"]["value"]) == (3, 2)
    assert o["human_response_p50"]["sample_size"] == 1
    a = await report("ai")
    assert a["ai_turns"]["value"] == 3 and a["groundedness"]["kind"] == "simulated"
    assert a["no_answer_rate"]["value"] == pytest.approx(1 / 3)

    assert (await report("operations", "?origin=seed"))["conversations_started"]["value"] == 0
    past = await report("operations", "?from=2020-01-01&to=2020-01-31")
    assert past["conversations_started"]["value"] == 0
    r = await client.get("/analytics/ai?from=2026-02-01&to=2026-01-01", headers=boss)
    assert r.json()["code"] == "invalid_period"
    r = await client.get("/analytics/export?report=business", headers=boss)
    assert r.headers["content-type"].startswith("text/csv")
    assert "Automation rate,0.5,ratio,measured,2" in r.text
    assert (await client.get("/analytics/evaluations", headers=boss)).json()["retrieval"]


async def test_demo_data(
    app: FastAPI,
    client: httpx.AsyncClient,
    worker_container: Container,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(seed, "SAMPLES", [seed.SAMPLES[0], seed.SAMPLES[7], seed.SAMPLES[17]])
    api = app.state.container
    seeder = seed.Seeder(api.settings, api, worker_container)
    created = await seeder.organization("northwind", "Northwind Outfitters")
    assert created
    workspace, people = created
    assert await seeder.documents("northwind", workspace, people["admin"]) == 8
    for n, sample in enumerate(seed.SAMPLES):
        await seeder.conversation(sample, people, n * 24)
    assert await seeder.organization("northwind", "again") is None  # a second run is harmless
    r = await client.post(
        "/auth/login",
        json={
            "tenant_slug": "northwind",
            "email": "manager@northwind.example",
            "password": seed.PASSWORD,
        },
    )
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.get("/analytics/operations?origin=seed", headers=headers)
    started = values(r.json())["conversations_started"]
    assert (started["value"], started["kind"]) == (3, "simulated")
    r = await client.get("/analytics/operations", headers=headers)
    assert values(r.json())["conversations_started"]["value"] == 0  # not mixed with real use
