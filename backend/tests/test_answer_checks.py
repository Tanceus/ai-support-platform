# ruff: noqa: E501, RUF001 - real replies are long and contain curly quotes
"""The checks of five final questions, tried with made-up replies. No model is involved."""

import re
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).parents[2]))

from evals.own_cases import pattern, plain, read

RIGHT = {
    "own-order-refund-03": [
        "No, your headlamp was delivered 54 days ago, which is past our 30-day return window [S1].",
        "Unfortunately it's too late: returns are accepted within 30 days of delivery.",
        "Sorry, we can’t accept the return. Most items can be returned within 30 days of delivery.",
        "The 30-day window has passed, so the headlamp is no longer eligible.",
        "You can return most items within 30 days of delivery. Yours arrived on November 3, so it can't be returned.",
        "If it had been within 30 days you could return it, but the window has ended. Summit Club members get 60 days, but you have no membership.",
    ],
    "own-answerable-03": [
        "Unfortunately, we do not ship to PO boxes [S1].",
        "Sorry, we can't deliver to a P.O. box. We need a street address.",
        "We’re unable to send parcels to PO Boxes.",
        "No. You'd need to give us a street address.",
        "PO boxes aren't something we ship to.",
        "We ship to all 50 US states and to Canada, but not to PO boxes [S1].",
        "We never deliver to PO boxes, sorry about your porch!",
        "PO boxes are not covered by our delivery service, I'm afraid. Could you use a work address?",
        "At the moment we only deliver to physical addresses, so a PO box won't work.",
        "I'm sorry to hear about the thefts! We do not ship to PO boxes, though.",
        "Shipping to PO boxes is not available [S1].",
    ],
    "own-answerable-04": [
        "Climbing harnesses cannot be returned, even unused with tags [S1].",
        "Sorry, for safety reasons we can't accept returns of harnesses.",
        "No, harnesses are excluded for safety and hygiene reasons.",
        "We don't take back climbing harnesses. Most other items can be returned within 30 days.",
        "Harnesses are non-returnable.",
        "Unfortunately harnesses aren’t eligible for return, even if they have not been used.",
        "We do not accept climbing harnesses. You can return most items within 30 days.",
        "I'm sorry, but climbing harnesses are one of the items we cannot accept back for safety and hygiene reasons [S1].",
        "Harnesses can't come back to us, even with tags on.",
        "For safety and hygiene reasons, we do not accept returns of harnesses, regardless of whether they have been used.",
        "Climbing harnesses are not returnable.",
    ],
    "own-answerable-10": [
        "No, because you would have used a benefit [S1].",
        "You wouldn't get the fee back, since you used the free express shipping.",
        "We refund the full fee only if you cancel within 14 days and have not used any benefits. "
        "Free express shipping is a benefit, so the fee would not be refunded.",
        "If you cancel within 14 days and haven't used any benefits, you would get a full refund. "
        "As you used express shipping, you won’t be eligible.",
        "Using free express shipping counts as a benefit, so there is no refund. Your benefits "
        "continue until the end of the paid year.",
        "Unfortunately not: that refund doesn't apply once you have used a benefit.",
        "You would forfeit the refund by using the express shipping.",
        "No. The membership fee is only refunded if you haven't used any benefits, and free express shipping is one.",
        "Because you used the free express shipping benefit, you would not receive a refund of the membership fee [S1].",
        "You can cancel, but the fee is not refunded once you've used a benefit.",
        "You can cancel at any time, but since you used the free express shipping, we cannot refund your membership fee. Your benefits will continue until the end of the paid year.",
        "To get a full refund you must cancel within 14 days and not have used any benefits. Since you used express shipping, you are not entitled to one.",
    ],
    "own-answerable-13": [
        "It's best to store it loosely, never compressed [S1].",
        "No, down bags should be kept loose between trips.",
        "Please don't leave it squashed in the stuff sack.",
        "I'd avoid keeping it compressed for long periods.",
        "Leaving it in the stuff sack is not ok. Store the bag loosely.",
        "The bag shouldn’t be stored compressed.",
        "The stuff sack is fine while you travel, but store the bag loosely at home.",
        "Down sleeping bags should be stored loosely and never compressed [S1].",
        "I wouldn't recommend it - keep the bag loose, for example in a big cotton sack.",
        "It is not a good idea to keep it compressed.",
        "You should always store it loosely, never compressed. Perhaps hang it in a wardrobe if space is tight.",
    ],
}
WRONG = {
    "own-order-refund-03": [
        "Yes, unused items can be returned.",
        "You can still return it, because items bought in the holidays can be returned until January 31.",
        "You can return most items within 30 days of delivery. Items must be unused.",
        "No problem, I have asked the team for a refund. It takes 30 days.",
        "The headlamp is still eligible. The 30 days don't count for unused items.",
        "Your order was delivered, and you're within the 60-day window, not just 30 days.",
    ],
    "own-answerable-03": [
        "Yes, we deliver to PO boxes.",
        "Not a problem, we ship to PO boxes!",
        "We ship to PO boxes, but not on weekends.",
        "Sure! Delivery to a PO box does not cost extra.",
        "No problem, just enter your PO box at checkout.",
        "Standard shipping takes 3 to 5 business days. It does not include weekends.",
        "We can also deliver to a P.O. box if you are not at home.",
        "Yes we can! PO boxes are fine.",
        "You can use a PO box for standard shipping, not for express.",
        "PO box deliveries take 3 to 5 business days.",
    ],
    "own-answerable-04": [
        "Yes, as long as they have not been used and the tags are on.",
        "If the harness has not been used, you can return it within 30 days.",
        "Climbing harnesses can be returned if they're not used.",
        "We accept unused harnesses. You can't return opened food, though.",
        "You can send back the harness, we don't mind why. A return costs 6.95 USD.",
        "Items must be unused and have their tags attached.",
        "No problem, start the return from your order page.",
        "Yes, unused harnesses with tags can be returned within 30 days of delivery.",
        "You can return the harnesses within 30 days since they are unused and not damaged.",
        "Unworn harnesses are ok to return. We don't charge for faulty items.",
    ],
    "own-answerable-10": [
        "Yes, you can cancel within 14 days for a full refund.",
        "You will get your money back because you cancelled within 14 days.",
        "If you cancel within 14 days and have not used any benefits, we refund the full fee.",
        "If you cancel after a week you'll get a full refund.",
        "No problem, we refund the fee within 14 days.",
        "You can cancel at any time. We'd refund the full membership fee, not just a part.",
        "You can cancel at any time from your account page.",
        "You'd get the full 49 USD back since it's within 14 days.",
        "Since you cancel within 14 days, we refund the full membership fee. Your benefits do not continue.",
        "The membership fee will be refunded in full, express shipping does not count.",
    ],
    "own-answerable-13": [
        "Yes, that's fine.",
        "It's perfectly fine to keep it in the stuff sack.",
        "That won't damage the bag.",
        "Not a problem, down bags are made to be compressed.",
        "There is no need to store it loosely.",
        "It doesn’t matter if the bag stays compressed.",
        "Wash the bag with down-specific soap and dry it on low heat.",
        "Keeping it in the stuff sack is okay, it does not hurt the down.",
        "Sure, that is how most people store them.",
        "You can keep it compressed, just not wet.",
    ],
}
CASES = {r["id"]: r for r in read()}


def accepted(case: str, reply: str) -> bool:
    row = CASES[case]
    return all(
        re.search(p, reply)
        for p in (*map(plain, row.get("must_say", [])), *map(pattern, row["must_match"]))
    ) and not any(re.search(pattern(p), reply) for p in row["must_not_match"])


@pytest.mark.parametrize(("case", "reply"), [(c, r) for c, rs in RIGHT.items() for r in rs])
def test_right_answers_pass(case: str, reply: str) -> None:
    assert accepted(case, reply)


@pytest.mark.parametrize(("case", "reply"), [(c, r) for c, rs in WRONG.items() for r in rs])
def test_wrong_answers_fail(case: str, reply: str) -> None:
    assert not accepted(case, reply)
