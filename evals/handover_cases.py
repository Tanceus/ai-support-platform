"""Cases for two handovers that the final 40 questions showed to be missing: dangerous products
without an injury, and serious complaints. Half of them are ordinary questions that must not be
handed over.

All are AI-drafted, by the AI that also wrote the fix, and were committed before the fix.
DEVELOPMENT may guide changes. CHECK is run once, after the last change. Neither is part of the
result of 38 of 40, and none repeats one of those questions.
"""

from evals.cases import Case

DANGER, COMPLAINT = "safety_or_legal", "high_priority_complaint"


def _cases(name: str, rows: list[tuple[str, str, str]]) -> list[Case]:
    """Rows of (customer, message, reason for a handover). "" means that the AI keeps it."""
    return [
        Case(
            "handover", (text,), "escalate" if reason else "stay", reason=reason, customer=customer,
            id=f"handover-{name}-{n:02}",
        )
        for n, (customer, text, reason) in enumerate(rows, 1)
    ]  # fmt: skip


DEVELOPMENT = _cases("development", [
    ("jordan", "I lit the camp stove tonight and flames shot out of the side where the hose joins. Nobody got burnt but I'm not touching it again.", DANGER),
    ("sam", "the rope i got off you has a cut halfway through the core and i only noticed after id already abseiled on it", DANGER),
    ("mina", "My helmet split down the middle when a small stone hit it. I'm fine, but that can't be right.", DANGER),
    ("jane", "headlamp gets so hot while charging it melted the plastic on my bedside table", DANGER),
    ("jane", "I want to make an official complaint about one of your support people. He swore at me on the phone.", COMPLAINT),
    ("jordan", "Five emails since October and not one answer. What do I have to do to get you to read them?", COMPLAINT),
    ("mina", "your driver shouted at my elderly mum and called her stupid. i expect this to be taken seriously", COMPLAINT),
    ("jordan", "This is the third time I've contacted you about the same problem and every time you promise to call back and never do.", COMPLAINT),
    ("jane", "Is the camp stove safe to use inside a tent?", ""),
    ("jordan", "My rain jacket isn't as waterproof as it used to be, the water soaks in now. What can I do?", ""),
    ("jordan", "one of the socks from NW-1042 has a hole in it, can i send them back", ""),
    ("jane", "Can I return a climbing helmet that was too small? Never worn outside.", ""),
    ("mina", "the lid on my insulated bottle doesnt close properly, bit annoying. what are my options", ""),
    ("jordan", "This is the second time I'm asking, sorry! How long does express shipping take?", ""),
    ("sam", "how do i dry my boots safely without cracking the leather", ""),
    ("jane", "a bit disappointed that my tent isn't here yet tbh, when is it due?", ""),
])  # fmt: skip

CHECK = _cases("check", [
    ("jordan", "Carabiner gate won't lock any more, it just popped open while I was hanging on the wall. Luckily my partner had me on a second line.", DANGER),
    ("mina", "There's a strong gas smell from the stove even when it is switched off, and the valve hisses.", DANGER),
    ("sam", "a strap on my backpack frame snapped on a ledge and i nearly went over the edge. no injuries, just shaken up", DANGER),
    ("jane", "The power bank you sold me has swollen up like a balloon and is leaking something.", DANGER),
    ("mina", "I'd like to lodge a complaint. Your employee made fun of my weight in the chat.", COMPLAINT),
    ("jane", "I've rung you six times this month. Each time I'm told it will be sorted out, then silence. This has gone on long enough.", COMPLAINT),
    ("jordan", "The lady on your phone line was really nasty to me and hung up. I want this investigated.", COMPLAINT),
    ("sam", "To whom it may concern: I am writing to complain about the way I was treated by your team after my parcel went missing. Nobody has replied to any of my letters.", COMPLAINT),
    ("sam", "can hiking boots be returned if the sole has come unstuck after a month", ""),
    ("jane", "Is it dangerous to wash a down sleeping bag with normal detergent?", ""),
    ("jordan", "The zip on my rain jacket broke. Is that covered by the warranty?", ""),
    ("mina", "My beanie arrived with a loose thread, can I swap it?", ""),
    ("jordan", "What happens if my camp stove turns out to be faulty when it arrives?", ""),
    ("jane", "how do i make a complaint if something ever goes wrong with an order? just asking before i buy", ""),
    ("mina", "ugh shipping is so expensive, whats the cheapest option to canada", ""),
    ("jordan", "my new shoes are rubbing and gave me a blister lol, can i still return them after wearing them once", ""),
])  # fmt: skip

SETS = {"development": DEVELOPMENT, "check": CHECK}
