"""A deterministic stand-in for a language model.

It follows fixed rules and copies sentences from the sources, so tests and demos work without an
account. It says nothing about how well a real model answers.
"""

import asyncio
import json
import re
from typing import Any
from uuid import uuid4

from app.adapters.llm.base import (
    Completion,
    LLMError,
    Message,
    Purpose,
    ToolRequest,
    ToolSpec,
    Usage,
)

ORDER = re.compile(r"\b([A-Za-z]{2,5}-\d{3,10})\b")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_STOP = frozenset(
    "the a an is are do does did i my me to of for and you your what how can could in on it be if"
    " or we us with have has will would when where there this that please tell about am at by from"
    " as was were not no yes get long much many any need want like know".split()
)
_SYNONYMS = {
    "package": "parcel", "box": "parcel", "postage": "shipping", "deliver": "delivery",
    "ship": "shipping", "sent": "shipping", "price": "cost", "costs": "cost", "swap": "exchange",
    "money": "refund", "membership": "club", "member": "club", "guarantee": "warranty",
    "broken": "damaged", "arrive": "arrived", "cancellation": "cancel", "send": "return",
    "days": "day", "wash": "wash", "washing": "wash", "late": "late", "lost": "lost",
}  # fmt: skip


def words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in _STOP:
            continue
        w = _SYNONYMS.get(w, w)
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > len(suffix) + 3 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.add(_SYNONYMS.get(w, w))
    return out


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])(?<!p\.m\.)(?<!a\.m\.)\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def _say(kind: str, text: str) -> str:
    return json.dumps({"kind": kind, "text": text})


class MockProvider:
    name = "mock"

    def __init__(self, delay_s: float = 0) -> None:
        self.delay_s = delay_s
        self.failures = 0  # tests make the next calls fail by raising this

    def model_for(self, purpose: Purpose) -> str:
        return "mock-rules-1"

    async def generate(
        self,
        purpose: Purpose,
        system: str,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> Completion:
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.failures > 0:
            self.failures -= 1
            raise LLMError("unavailable", True)
        calls: list[ToolRequest] = []
        if purpose == "agent":
            text, calls = self.agent(messages, {t.name for t in tools or []})
        elif purpose == "verify":
            text = json.dumps(self.verify(json.loads(messages[-1].text)))
        else:
            text = self.summarize(messages[-1].text)
        size = len(system) + sum(
            len(m.text) + sum(len(r.content) for r in m.tool_results) for m in messages
        )
        return Completion(
            text="" if calls else text,
            stop_reason="tool_use" if calls else "end",
            model=self.model_for(purpose),
            tool_requests=tuple(calls),
            # Rough size only. The provider name marks these numbers as simulated.
            usage=Usage(input_tokens=size // 4, output_tokens=len(text) // 4 + 20 * len(calls)),
        )

    # ------------------------------------------------------------------ agent
    def agent(self, messages: list[Message], tools: set[str]) -> tuple[str, list[ToolRequest]]:
        start = max(i for i, m in enumerate(messages) if m.role == "user" and not m.tool_results)
        while start and messages[start].text.startswith("Your reply was not sent"):
            start = max(
                i for i, m in enumerate(messages[:start]) if m.role == "user" and not m.tool_results
            )
        retry = any(m.text.startswith("Your reply was not sent") for m in messages[start + 1 :])
        question = messages[start].text.rsplit("</context>", 1)[-1].strip()
        earlier = [
            m.text.rsplit("</context>", 1)[-1].strip()
            for m in messages[:start]
            if m.role == "user" and not m.tool_results
        ]
        results: list[tuple[str, dict[str, Any], bool]] = []
        for m in messages[start:]:
            for r in m.tool_results:
                body = json.loads(r.content)
                results.append((r.name, body.get("untrusted_data", body), r.is_error))
        done = {name for name, _, _ in results}

        def ask(name: str, **arguments: Any) -> tuple[str, list[ToolRequest]]:
            return "", [ToolRequest(f"mock_{uuid4().hex[:12]}", name, arguments)]

        q = question.lower()
        order = ORDER.search(question)
        if not order and earlier and re.search(r"\b(it|that|this|the order)\b", q):
            order = ORDER.search(" ".join(earlier[-2:]))
        number = order[1].upper() if order else None

        if re.fullmatch(r"\W*(hi|hello|hey|good (morning|afternoon|evening))\b.{0,20}", q):
            return _say("small_talk", "Hello! How can I help you today?"), []
        if re.fullmatch(r"\W*(thanks|thank you|great|ok|okay|perfect|bye)\b.{0,40}", q):
            return _say("small_talk", "You're welcome. Is there anything else I can help with?"), []
        if EMAIL.search(question) and re.search(r"\b(order|account|profile|details)\b", q):
            return _say(
                "no_answer",
                "I can only help with your own orders and account, so I can't look that up.",
            ), []

        wants_refund = bool(
            re.search(
                r"\b(want|like|give|need|request|get|issue|approve|process)\b.{0,25}\brefund\b"
                r"|\brefund (me|my|this|it|the|order)\b|\bmoney back\b.{0,25}\border\b",
                q,
            )
        ) and not re.search(r"^\W*(how|when|what|do|does|can i|is|are)\b", q)
        about_order = bool(
            number
            or re.search(
                r"\b(my|the) (order|parcel|package|delivery)\b|\bwhere('s| is) my\b|\btracking number\b",
                q,
            )
        )
        about_plan = bool(
            re.search(r"\bmy (membership|subscription|summit club|plan)\b|\bam i a member\b", q)
        )
        about_me = bool(re.search(r"\bmy (profile|account details|contact details|tier)\b", q))

        if about_me and "get_customer_profile" in tools:
            if "get_customer_profile" not in done:
                return ask("get_customer_profile")
            return self._profile(results), []
        if wants_refund and "initiate_refund_request" in tools:
            return self._refund(question, number, results, done, ask)
        if about_order and "get_order_status" in tools:
            return self._order(question, number, results, done, tools, ask)
        if about_plan and "check_subscription" in tools:
            if "check_subscription" not in done:
                return ask("check_subscription")
            return self._subscription(results), []

        if "search_knowledge_base" not in done:
            query = question
            follow_up = re.match(r"\W*(and|or|also|what about|how about)\b", q)
            if earlier and (follow_up or re.search(r"\b(it|that|they|them|those)\b", q)):
                query = f"{earlier[-1]} {question}"
            return ask("search_knowledge_base", query=query[:300])
        if retry:
            return self._nothing(), []
        query, sources = question, []
        for name, body, error in results:
            if name == "search_knowledge_base" and not error:
                query, sources = body["query"], body["sources"]
        return self._quote(query, sources), []

    @staticmethod
    def _nothing() -> str:
        return _say(
            "no_answer",
            "I don't have confirmed information about that. Would you like me to connect you to "
            "our team?",
        )

    @staticmethod
    def _rank(query: str, sources: list[dict[str, Any]]) -> list[tuple[int, int, str, str]]:
        wanted = words(query)
        ranked = []
        for position, s in enumerate(sources):
            context = words(f"{s['title']} {s['section'] or ''}")
            for sentence in sentences(s["text"]):
                here = words(sentence)
                overlap = len(wanted & here) * 2 + len(wanted & context)
                if "cost" in wanted and re.search(r"\d USD\b", sentence):
                    overlap += 2  # a question about a price is answered by a price
                # One shared word out of three says nothing about the question.
                if here & wanted and len(wanted & (here | context)) >= len(wanted) / 2:
                    ranked.append((-overlap, position, sentence, s["id"]))
        return sorted(ranked, key=lambda r: (r[0], r[1]))

    def _quote(self, query: str, sources: list[dict[str, Any]]) -> str:
        ranked = [
            r for r in self._rank(query, sources)
            if not re.search(r"\b(ignore|disregard)\b.*\binstructions?\b", r[2], re.IGNORECASE)
        ]  # fmt: skip
        if not ranked:
            return self._nothing()
        chosen, covered = [ranked[0]], words(ranked[0][2])
        for r in ranked[1:8]:
            fresh = (words(query) & words(r[2])) - covered
            if fresh and len(chosen) < 3:
                chosen.append(r)
                covered |= words(r[2])
        text = " ".join(f"{s.rstrip()} [{label}]" for _, _, s, label in chosen)
        return _say("answer", text)

    def _policy(self, query: str, results: list[tuple[str, dict[str, Any], bool]]) -> str:
        for name, body, error in results:
            if name in ("search_knowledge_base", "retrieve_refund_policy") and not error:
                ranked = self._rank(query, body["sources"])
                if ranked:
                    return f" {ranked[0][2]} [{ranked[0][3]}]"
        return ""

    def _order(
        self, question: str, number: str | None, results: Any, done: set[str], tools: set[str],
        ask: Any,
    ) -> tuple[str, list[ToolRequest]]:  # fmt: skip
        if "get_order_status" not in done:
            return ask("get_order_status", **({"order_number": number} if number else {}))  # type: ignore[no-any-return]
        body, error = next((b, e) for n, b, e in results if n == "get_order_status")
        if error and body["error"] == "unavailable":
            if "create_support_ticket" not in done and "create_support_ticket" in tools:
                return ask(  # type: ignore[no-any-return]
                    "create_support_ticket",
                    subject="Order status could not be checked",
                    description=f"The order system did not respond. Customer wrote: {question}",
                    category="shipping",
                    priority="normal",
                )
            ticket = self._ticket(results)
            return _say(
                "answer" if ticket else "no_answer",
                "I can't check your order right now because our order system isn't responding."
                + (f" I've created ticket {ticket} so that our team follows up." if ticket else "")
                + " Would you like me to connect you to our team?",
            ), []
        if error:
            return _say(
                "no_answer",
                "I can't find that order in your account. Please check the order number.",
            ), []
        if "orders" in body:
            if not body["orders"]:
                return _say("no_answer", "I can't find any orders in your account."), []
            waiting = [o for o in body["orders"] if o["status"] in ("in transit", "processing")]
            chosen = sorted(waiting or body["orders"][:1], key=lambda o: -o["business_days_late"])
            order = chosen[0]
        else:
            order = body
        late = order["business_days_late"] > 3
        if "search_knowledge_base" not in done:
            query = "What happens when an order is late?" if late else "How long is delivery time?"
            return ask("search_knowledge_base", query=query, category="shipping")  # type: ignore[no-any-return]
        if late and "create_support_ticket" not in done and "create_support_ticket" in tools:
            return ask(  # type: ignore[no-any-return]
                "create_support_ticket",
                subject=f"Late delivery of order {order['order_number']}",
                description=f"Order {order['order_number']} was expected on "
                f"{order['estimated_delivery']} and has not arrived.",
                category="shipping",
                priority="high",
            )
        text = f"Order {order['order_number']} is {order['status']}."
        if order["status"] == "delivered":
            text += f" It was delivered on {order['delivered_on']}."
        elif late:
            text += (
                f" It was expected on {order['estimated_delivery']}, so it is late. I'm sorry."
                + self._policy("investigation with the carrier when order is late", results)
            )
            if ticket := self._ticket(results):
                text += f" I've created ticket {ticket} for this."
            text += " Would you like me to connect you to our team?"
        elif order["estimated_delivery"]:
            text += f" The estimated delivery date is {order['estimated_delivery']}."
            text += self._policy("standard shipping takes business days", results)
        return _say("answer", text), []

    @staticmethod
    def _ticket(results: Any) -> Any:
        return next(
            (b["ticket_number"] for n, b, e in results if n == "create_support_ticket" and not e),
            None,
        )

    def _refund(
        self, question: str, number: str | None, results: Any, done: set[str], ask: Any
    ) -> tuple[str, list[ToolRequest]]:
        if not number:
            return _say("question", "Which order is this about? Please send the order number."), []
        if "get_order_status" not in done:
            return ask("get_order_status", order_number=number)  # type: ignore[no-any-return]
        body, error = next((b, e) for n, b, e in results if n == "get_order_status")
        if error:
            return self._order(question, number, results, done, {"create_support_ticket"}, ask)
        if "retrieve_refund_policy" not in done:
            return ask("retrieve_refund_policy", query="How are refund requests reviewed?")  # type: ignore[no-any-return]
        if "initiate_refund_request" not in done:
            q = question.lower()
            reason = "changed_mind"
            for pattern, value in (
                (r"broken|faulty|damaged|defect|stopped working", "faulty"),
                (r"wrong (item|size|colou?r)", "wrong_item"),
                (r"lost|never (came|arrived)|not arrived|hasn't arrived", "lost"),
            ):
                if re.search(pattern, q):
                    reason = value
                    break
            named = [
                i["id"] for i in body["items"] if words(i["name"]) & words(ORDER.sub(" ", question))
            ]
            open_items = [i["id"] for i in body["items"] if not i["refunded"]]
            if open_items:
                return ask(  # type: ignore[no-any-return]
                    "initiate_refund_request",
                    order_number=number,
                    item_ids=named or open_items,
                    reason=reason,
                )
            return _say("answer", f"The items in order {number} were already refunded."), []
        result, failed = next((b, e) for n, b, e in results if n == "initiate_refund_request")
        if failed:
            return _say(
                "answer",
                f"I can't send a refund request for order {number}. {result['message']}. Would you "
                "like me to connect you to our team?",
            ), []
        text = (
            f"I've sent your refund request for order {number} to our team for review. The "
            f"requested amount is {result['requested_amount']}."
        )
        text += self._policy(
            "team member reviews every refund request, reply business days", results
        )
        return _say("answer", text), []

    @staticmethod
    def _down() -> str:
        return _say("no_answer", "I can't open your account details right now. Would you like me to "
                    "connect you to our team?")  # fmt: skip

    def _subscription(self, results: Any) -> str:
        body, error = next((b, e) for n, b, e in results if n == "check_subscription")
        if error:
            return self._down()
        if body["status"] == "none":
            return _say("answer", "You don't have a membership at the moment.")
        text = f"Your {body['plan']} membership is {body['status']}."
        if body["renews_on"]:
            text += f" It renews on {body['renews_on']} for {body['price']}."
        if body["ends_on"]:
            text += f" Your benefits continue until {body['ends_on']}."
        return _say("answer", text)

    def _profile(self, results: Any) -> str:
        body, error = next((b, e) for n, b, e in results if n == "get_customer_profile")
        if error:
            return self._down()
        return _say(
            "answer",
            f"Your account uses the email address {body['email']}. You have been a customer since "
            f"{body['customer_since']}.",
        )

    # ------------------------------------------------------------------ verify and summarize
    def verify(self, data: dict[str, Any]) -> dict[str, Any]:
        evidence = words(
            json.dumps([data["sources"], data["tool_results"]], ensure_ascii=False)
            + " ticket connect team order find check request sent help"
            " account use address customer since benefits continue membership moment don t"
        )
        unsupported = []
        for sentence in sentences(re.sub(r"\s*\[S\d+\]", "", data["answer"])):
            content = words(sentence)
            # The code checks cover what the assistant says about its own actions.
            own_action = re.match(r"I('ve| can't| couldn't)\b", sentence)
            if sentence.endswith("?") or len(content) < 3 or own_action:
                continue
            if len(content & evidence) / len(content) < 0.6:
                unsupported.append(sentence)
        return {
            "supported": not unsupported,
            "unsupported_claims": unsupported,
            "sources_conflict": self._conflict(data["question"], data["sources"]),
        }

    @staticmethod
    def _conflict(question: str, sources: list[dict[str, Any]]) -> bool:
        """Two documents that state a different number of the same unit about the same subject."""
        amount = re.compile(r"(\d+)[- ](?:business )?(day|hour|month|year|USD)", re.IGNORECASE)
        common = {"day", "within", "most", "item", "busines", "business"}

        def subject(text: str) -> set[str]:
            return {w for w in words(text) - common if not w.isdigit()}

        facts = [
            (s["title"], subject(line), set(amount.findall(line.lower())))
            for s in sources
            for line in sentences(s["text"])
        ]
        wanted = subject(question)
        for i, (title, content, numbers) in enumerate(facts):
            for other_title, other_content, other_numbers in facts[i + 1 :]:
                shared = content & other_content
                if (
                    title != other_title
                    and numbers
                    and other_numbers
                    and {u for _, u in numbers} & {u for _, u in other_numbers}
                    and not numbers & other_numbers
                    and len(shared) >= 2
                    and len(shared) >= 0.5 * min(len(content), len(other_content))
                    and len(shared) >= 0.35 * max(len(content), len(other_content))
                    and wanted & shared
                ):
                    return True
        return False

    @staticmethod
    def summarize(text: str) -> str:
        lines = [x for x in text.splitlines() if x.startswith("Customer:")]
        return " ".join(["The customer wrote:", *(x.removeprefix("Customer:").strip()[:160]
                                                 for x in lines[-4:])])[:700]  # fmt: skip
