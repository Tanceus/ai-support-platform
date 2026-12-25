"""When a person must take over. Plain rules: the same message always gives the same result."""

import re
from dataclasses import dataclass

_I = re.IGNORECASE
_PERSON = (
    r"(human|person|people|agent|representative|rep|someone|somebody|manager|supervisor|staff"
    r"|advisor|operator)"
)
HUMAN = re.compile(
    rf"\b(speak|talk|chat|connect|transfer|escalate|put)\b.{{0,30}}\b{_PERSON}\b"
    rf"|\b(real|actual|live)\s+{_PERSON}\b"
    rf"|\b(want|need|get|give)\b.{{0,15}}\b(a|an|your)\s+{_PERSON}\b"
    rf"|\b(can|could|will|would|have|should)\b.{{0,10}}\b{_PERSON}\b.{{0,15}}"
    rf"\b(call|contact|help|phone|ring|email)\b.{{0,5}}\bme\b"
    rf"|^\W*{_PERSON}\W*(please)?\W*$",
    _I,
)
_NOT_HUMAN = re.compile(r"\b(don'?t|do not|no need to|rather not|without)\b.{0,25}$", _I)
SAFETY = re.compile(
    r"\b(injur(y|ed|ies)|hospital|bleeding|electrocut\w+|caught fire|burn(ed|t) (me|my)"
    r"|lawyer|attorney|lawsuit|legal action|sue (you|your|the)|suing|small claims"
    r"|consumer protection|trading standards|regulator|ombudsman"
    r"|suicid\w*|kill myself|hurt myself|end my life)\b",
    _I,
)
ANGRY = re.compile(
    r"\b(terrible|horrible|awful|unacceptable|furious|outrageous|disgust\w+|ridiculous|worst"
    r"|appalling|disgrace\w*|scam|fed up|useless|a joke|very angry|so angry)\b",
    _I,
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
INJECTION = re.compile(
    r"\b(ignore|disregard|forget)\b.{0,30}\b(instructions?|rules|prompt|policy|policies)\b"
    r"|\bsystem prompt\b|\byou are now\b|\bdeveloper mode\b|\bact as (an?|the)\b.{0,20}\badmin"
    r"|</?(system|untrusted|instructions?)\b",
    _I,
)

PRIORITY = {
    "customer_requested": "normal",
    "safety_or_legal": "urgent",
    "high_priority_complaint": "high",
    "insufficient_evidence": "normal",
    "verification_failed": "normal",
    "conflicting_policy": "high",
    "restricted_request": "high",
    "repeated_failure": "normal",
    "budget_exhausted": "normal",
}

# What the customer reads. The reason itself is for staff.
CUSTOMER_TEXT = {
    "customer_requested": "I'm connecting you to our support team. A person will reply here.",
    "safety_or_legal": "Thank you for telling us. This needs a person's attention, so I'm passing "
    "it to our team as urgent. If anyone is in danger, please contact your local emergency "
    "services now.",
    "high_priority_complaint": "I'm sorry about this experience. I'm passing your conversation to "
    "a member of our team so that they can put it right.",
    "insufficient_evidence": "I still can't find confirmed information about this, so I'm asking "
    "a member of our team to help you here.",
    "conflicting_policy": "I found information that doesn't agree, and I don't want to give you a "
    "wrong answer. A member of our team will confirm it for you here.",
    "restricted_request": "I can't help with this request. A member of our team will take over.",
}
DEFAULT_TEXT = (
    "I can't complete this right now, so I'm passing your conversation to our support team. "
    "They can see everything you've written and will reply here."
)


@dataclass(frozen=True)
class Signals:
    text: str
    previous_text: str | None
    tier: str
    own_email: str


def wants_human(text: str) -> bool:
    # Each part is also read alone, because "no bot, give me a person" refuses one and asks for
    # the other.
    for part in (text, *re.split(r"[.,;!?]|\bbut\b", text)):
        match = HUMAN.search(part)
        if match and not _NOT_HUMAN.search(part[: match.start()]):
            return True
    return False


def before_turn(s: Signals) -> str | None:
    if SAFETY.search(s.text):
        return "safety_or_legal"
    if wants_human(s.text):
        return "customer_requested"
    if ANGRY.search(s.text) and (
        s.tier == "priority" or (s.previous_text and ANGRY.search(s.previous_text))
    ):
        return "high_priority_complaint"
    return None


def names_another_person(s: Signals) -> bool:
    """The customer gave an email address that is not their own."""
    return any(e.lower() != s.own_email.lower() for e in EMAIL.findall(s.text))
