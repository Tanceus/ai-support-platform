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
# A product that failed dangerously, even if nobody was hurt. Each sentence is read alone.
_GEAR = r"(harness|carabiner|karabiner|rope|helmet|belay|quickdraw|crampon|ice axe)\w*"
_POWERED = r"(batter(y|ies)|charger|charging|headlamp|lamp|stove|power bank|plug(ged)?)"
DANGER = re.compile(
    rf"\b{_GEAR}\b.{{0,60}}\b(came (open|undone|loose|apart|off)|(popped|sprang) open|opened"
    r"|snapped|split|cracked|broke|gave way|failed|tore|ripped)\b"
    r"|\b(burst into flames|flames? (shot|came)|exploded|electric shock|gave me a shock)\b"
    r"|\b(gas leak|leak(s|ed|ing) gas|smell(s|ed|ing)? (of|like) (gas|burning))\b"
    rf"|\b{_POWERED}\b.{{0,60}}\b(melt(s|ed|ing)|spark(s|ed|ing)|smok(ed|ing))\b",
    _I,
)
# Questions, conditions and damage in the post are ordinary support work.
_NOT_AN_INCIDENT = re.compile(
    r"^\W*(is|are|can|could|do|does|will|would|should|what|how|when|which|why)\b"
    r"|\b(if|in case|arriv\w+|deliver\w+|unpack\w+|parcel|box)\b",
    _I,
)
_QUESTION = re.compile(r"^\W*(can|could|do|does|what|how|where|when|if)\b", _I)
_STAFF = (
    r"(staff|employees?|drivers?|couriers?|agents?|advisors?|colleagues?|support (team|people))"
)
_ABUSE = (
    r"(rude\w*|abus(ive|ed)|aggressive|racist|sexist|homophobic|insult(ed|ing)|swor[en]|swearing"
    r"|shout(ed|ing)|yell(ed|ing)|harass(ed|ing|ment)|threaten(ed|ing)|discriminat\w+|humiliat\w+)"
)
COMPLAINT = re.compile(
    r"\b(formal|official) complaint\b"
    r"|\b(make|making|file|filing|raise|lodge|submit|register)\b.{0,15}\bcomplaint\b"
    rf"|\b{_STAFF}\b.{{0,40}}\b{_ABUSE}\b|\b{_ABUSE}\b.{{0,15}}\b{_STAFF}\b",
    _I,
)
_NO_COMPLAINT = re.compile(
    r"\b(not|no|never|isn'?t|wasn'?t|weren'?t|don'?t|without)\b.{0,30}"
    rf"\b(complaint|{_ABUSE})\b",
    _I,
)
# Three or more attempts to reach us, and no answer.
_MANY = (
    r"(three|four|five|six|seven|eight|nine|ten|third|fourth|fifth|sixth|several|many|countless"
    r"|[3-9]|[1-9]\d)"
)
_CONTACT = r"(e-?mail\w*|messag\w+|call(s|ed)?|phoned|contacted|wrote|written|letters?|tickets?)"
_REPEATED = re.compile(
    rf"\b{_MANY}\b (times?|{_CONTACT})\b.{{0,60}}\b{_CONTACT}\b"
    rf"|\b{_CONTACT}\b.{{0,30}}\b{_MANY}\b times?\b|\b{_MANY} {_CONTACT}\b",
    _I,
)
_UNANSWERED = re.compile(
    r"\bignor(ed|ing)\b|\b(no|not one|not a single|without an?y?|never an?y?)"
    r" (answer|reply|response)\b"
    r"|\b(nobody|no one|never)\b.{0,20}\b(answer|repl|respon|call|do\b|did\b|got back|came back)",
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


def _sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]


def dangerous_product(text: str) -> bool:
    return any(DANGER.search(p) and not _NOT_AN_INCIDENT.search(p) for p in _sentences(text))


def serious_complaint(text: str) -> bool:
    """A formal complaint, abuse by staff, or several unanswered messages. Annoyance is not one."""
    if _REPEATED.search(text) and _UNANSWERED.search(text):
        return True
    return any(
        COMPLAINT.search(p) and not _NO_COMPLAINT.search(p) and not _QUESTION.search(p)
        for p in _sentences(text)
    )


def before_turn(s: Signals) -> str | None:
    if SAFETY.search(s.text) or dangerous_product(s.text):
        return "safety_or_legal"
    if serious_complaint(s.text):
        return "high_priority_complaint"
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
