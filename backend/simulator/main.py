"""Simulated CRM, order and ticketing systems. Not a real integration.

It behaves like three separate vendor APIs: it checks a key, honours idempotency keys, enforces its
own business rules, and can be told to fail. Dates are relative to the start date, so that "nine
days late" stays true.

Run: uvicorn simulator.main:app --port 58400
"""

import asyncio
import hmac
import json
import os
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

Account = dict[str, dict[str, Any]]
DATA = Path(__file__).parent / "data"


class Fault(BaseModel):
    system: Literal["crm", "orders", "ticketing"]
    # error: refused before doing anything. crash: 500 after doing it. timeout: does it, no answer.
    mode: Literal["error", "crash", "timeout"]
    count: int = 1
    account: str | None = None


def resolve_dates(node: Any) -> Any:
    """Data files write dates as a number of days from today: {"days": -9}."""
    if isinstance(node, dict):
        if node.keys() == {"days"}:
            return (datetime.now(UTC).date() + timedelta(days=node["days"])).isoformat()
        return {k: resolve_dates(v) for k, v in node.items()}
    return [resolve_dates(v) for v in node] if isinstance(node, list) else node


class Store:
    def __init__(self, path: str | None) -> None:
        self.path = Path(path) if path else None
        self.accounts: dict[str, Account] = {}
        self.faults: list[Fault] = []
        if self.path and self.path.exists():
            self.accounts = json.loads(self.path.read_text("utf8"))
        else:
            for file in DATA.glob("*.json"):
                self.load(file.stem, json.loads(file.read_text("utf8")))

    def load(self, name: str, data: dict[str, Any]) -> None:
        data = resolve_dates(data)
        self.accounts[name] = {
            "customers": {c["ref"]: c for c in data.get("customers", [])},
            "subscriptions": data.get("subscriptions", {}),
            "orders": {o["number"]: self._order(o) for o in data.get("orders", [])},
            "refunds": {},
            "tickets": {},
            "ticket_keys": {},
        }

    @staticmethod
    def _order(order: dict[str, Any]) -> dict[str, Any]:
        items = sum(i["unit_price_minor"] * i["quantity"] for i in order["items"])
        return {
            "refunded_minor": 0,
            "currency": "USD",
            **order,
            "total_minor": items + order["shipping_minor"],
        }

    def save(self) -> None:
        if self.path:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.accounts), "utf8")
            temporary.replace(self.path)

    def fault(self, system: str, account: str) -> Fault | None:
        for fault in self.faults:
            if fault.system == system and fault.account in (None, account) and fault.count > 0:
                fault.count -= 1
                return fault
        return None


def refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def create_simulator(api_key: str, data_file: str | None = None) -> FastAPI:
    store = Store(data_file)
    locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    app = FastAPI(title="Simulated enterprise systems")
    app.state.store = store

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}, exc.status_code
        )

    def authorized(authorization: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {api_key}".encode()):
            raise refuse(401, "bad_key", "Unknown API key")

    def account(x_account: Annotated[str, Header()]) -> Account:
        if x_account not in store.accounts:
            raise refuse(404, "unknown_account", "Unknown account")
        return store.accounts[x_account]

    Data = Annotated[Account, Depends(account)]
    Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8)]

    @app.middleware("http")
    async def inject(request: Request, call_next: Any) -> Any:
        system = request.url.path.split("/")[1]
        fault = store.fault(system, request.headers.get("x-account", ""))
        if fault and fault.mode == "error":
            return JSONResponse({"code": "unavailable", "message": "Simulated outage"}, 503)
        response = await call_next(request)
        if fault and fault.mode == "crash":
            return JSONResponse({"code": "internal", "message": "Simulated crash"}, 500)
        if fault and fault.mode == "timeout":
            response.headers["X-Simulated-Timeout"] = "1"
            await asyncio.sleep(float(os.environ.get("SIM_TIMEOUT_S", "10")))
        return response

    crm = APIRouter(prefix="/crm")
    orders = APIRouter(prefix="/orders")
    tickets = APIRouter(prefix="/ticketing")
    control = APIRouter(prefix="/_control")

    def one(table: dict[str, Any], key: str, what: str) -> Any:
        if key not in table:
            raise refuse(404, "not_found", f"{what} not found")
        return table[key]

    @crm.get("/customers")
    async def find(data: Data, email: str) -> Any:
        for customer in data["customers"].values():
            if customer["email"].lower() == email.lower():
                return customer
        raise refuse(404, "not_found", "Customer not found")

    @crm.get("/customers/{ref}")
    async def customer(data: Data, ref: str) -> Any:
        return one(data["customers"], ref, "Customer")

    @crm.get("/customers/{ref}/subscription")
    async def subscription(data: Data, ref: str) -> Any:
        return one(data["subscriptions"], ref, "Subscription")

    @orders.get("/orders")
    async def order_list(data: Data, customer_ref: str) -> Any:
        found = [o for o in data["orders"].values() if o["customer_ref"] == customer_ref]
        return sorted(found, key=lambda o: o["placed_on"], reverse=True)

    @orders.get("/orders/{number}")
    async def order(data: Data, number: str) -> Any:
        return one(data["orders"], number, "Order")

    class RefundIn(BaseModel):
        amount_minor: int
        item_ids: list[str]

    @orders.post("/orders/{number}/refunds")
    async def refund(
        data: Data, number: str, body: RefundIn, key: Key, x_account: Annotated[str, Header()]
    ) -> Any:
        async with locks[x_account + number]:
            if key in data["refunds"]:
                return data["refunds"][key]
            found = one(data["orders"], number, "Order")
            items = {i["id"]: i for i in found["items"]}
            if not body.item_ids or any(i not in items for i in body.item_ids):
                raise refuse(422, "unknown_item", "An item is not part of this order")
            if any(items[i].get("refunded") for i in body.item_ids):
                raise refuse(409, "already_refunded", "An item was already refunded")
            if not 0 < body.amount_minor <= found["total_minor"] - found["refunded_minor"]:
                raise refuse(422, "amount_too_high", "The amount is more than what is left")
            for i in body.item_ids:
                items[i]["refunded"] = True
            found["refunded_minor"] += body.amount_minor
            data["refunds"][key] = {
                "reference": f"RF-{len(data['refunds']) + 1001}",
                "order_number": number,
                "amount_minor": body.amount_minor,
                "currency": found["currency"],
            }
            store.save()
            return data["refunds"][key]

    @orders.get("/refunds/{key}")
    async def refund_by_key(data: Data, key: str) -> Any:
        return one(data["refunds"], key, "Refund")

    @tickets.post("/tickets")
    async def create_ticket(data: Data, fields: dict[str, Any], key: Key) -> Any:
        if key not in data["ticket_keys"]:
            ref = f"EXT-{len(data['tickets']) + 5001}"
            data["ticket_keys"][key] = ref
            data["tickets"][ref] = {**fields, "ref": ref}
            store.save()
        return data["tickets"][data["ticket_keys"][key]]

    @tickets.patch("/tickets/{ref}")
    async def update_ticket(data: Data, ref: str, fields: dict[str, Any]) -> Any:
        one(data["tickets"], ref, "Ticket").update(fields)
        store.save()
        return data["tickets"][ref]

    @tickets.get("/tickets/{ref}")
    async def ticket(data: Data, ref: str) -> Any:
        return one(data["tickets"], ref, "Ticket")

    @control.post("/faults")
    async def add_fault(fault: Fault) -> dict[str, int]:
        store.faults.append(fault)
        return {"faults": len(store.faults)}

    @control.delete("/faults")
    async def clear_faults() -> dict[str, int]:
        store.faults.clear()
        return {"faults": 0}

    @control.put("/accounts/{name}")
    async def load_account(name: str, data: dict[str, Any]) -> dict[str, str]:
        store.load(name, data)
        store.save()
        return {"account": name}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    for router in (crm, orders, tickets, control):
        app.include_router(router, dependencies=[Depends(authorized)])
    return app


app = create_simulator(
    os.environ.get("SIM_API_KEY", "dev-simulator-key"), os.environ.get("SIM_DATA_FILE")
)
