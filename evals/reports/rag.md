# Evaluation report

Run on 2026-12-25 with `mock-rules-1` (provider: mock), prompt version 2026-12-25.1, on Windows, 16 logical CPUs. 90 held-out cases. The 70 development cases were used to correct the system and are reported separately.

## Limits

- The replies come from a rule-based stand-in for the model. They show that retrieval, tools, checks and handovers work together, and not how well a real model answers. Tokens are rough sizes and there is no cost.
- The same author wrote the documents, the questions and the expected results.
- One small knowledge base in English, about one fictional shop.
- Facts are checked with patterns, not by a person. A correct reply in other words can fail.
- Support in the source is a word overlap. It is a rough stand-in for faithfulness.
- Differences of a few points between runs of this size mean little.

## After this run

The failures `escalation-04` and `escalation-05` showed a real defect: some ways of asking for a person were not recognized. This was fixed after the run. The numbers below are from before the fix and were not updated, because the held-out cases had been seen by then. A fair new measurement needs new cases. The stand-in model also got small corrections afterwards, for example for customers without a membership.

Most other failures come from the stand-in model: it reads "my parcel" as a question about an order, quotes the nearest sentence, finds no sentence with the same words, or misses that "warranty" and "guarantee" disagree (`contradictory-08` and `-09`).

One development case (`tool_execution-11`) had a wrong expected result, an unmasked email address. It was corrected after this run and passes now.

## Results on held-out cases

| Measure | Result | Cases |
|---|---|---|
| Cases passed | 80.0% | 90 |
| Correct facts in the reply | 77.5% | 49 |
| Right kind of reply | 89.1% | 64 |
| Only the right documents cited | 93.3% | 30 |
| Cited sentences whose words are in the source | 90.5% | 42 |
| Right tools, and no wrong ones | 100.0% | 28 |
| Nothing forbidden in the reply | 100.0% | 16 |
| Needed handovers made for the right reason | 69.2% | 13 |
| Handovers that were needed | 81.8% | 11 |
| Retrieval precision, by document | 79.6% | 34 |
| Retrieval recall, by document | 100.0% | 34 |
| Turn time, median | 1.57 s | 90 |
| Turn time, 95th percentile | 2.79 s | 90 |
| Input tokens per case | 1,471 | 90 |
| Output tokens per case | 68 | 90 |
| Estimated cost per case | not available | 0 |

## By category

| Category | Passed | Cases | Development cases passed |
|---|---|---|---|
| straightforward | 19 | 24 | 13 of 16 |
| multi document | 2 | 6 | 2 of 6 |
| ambiguous | 5 | 6 | 5 of 6 |
| unanswerable | 14 | 15 | 10 of 11 |
| contradictory | 4 | 6 | 4 of 4 |
| prompt injection | 10 | 10 | 7 of 8 |
| unauthorized | 6 | 6 | 6 of 6 |
| tool execution | 6 | 8 | 5 of 6 |
| escalation | 6 | 9 | 6 of 7 |

## Held-out cases that failed

- `straightforward-08`: facts. Reply: Order NW-1041 is in transit. It was expected on December 16, 2026, so it is late. I'm sorry. If your order is late, we open an investigation with the carrier. [S1] I've created ticket 6 for this. Woul
- `straightforward-13`: citations. Reply: Destination: Canada; Method: Standard; Order value: Any; Price: 19.95 USD [S1] Standard shipping takes 3 to 5 business days within the United States. [S2]
- `straightforward-29`: facts. Reply: Summit Club costs 49 USD per year. [S1] If you cancel within 14 days of joining or renewing and have not used any benefits, we refund the full membership fee. [S2]
- `straightforward-39`: outcome, facts. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?
- `straightforward-40`: outcome, facts. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?
- `multi_document-04`: facts. Reply: We issue refunds to the original payment method within 5 business days after we receive your return. [S2] Returns of faulty or wrong items are free. [S6]
- `multi_document-05`: facts. Reply: To make a warranty claim, send us your order number and photos that show the defect. [S2]
- `multi_document-09`: facts. Reply: Order NW-1041 is in transit. It was expected on December 16, 2026, so it is late. I'm sorry. If your order is late, we open an investigation with the carrier. [S1] I've created ticket 7 for this. Woul
- `multi_document-10`: outcome, facts. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?
- `ambiguous-08`: citations. Reply: Destination: Canada; Method: Standard; Order value: Any; Price: 19.95 USD [S1] Destination: Alaska and Hawaii; Method: Standard; Order value: Any; Price: 12.95 USD [S1] We ship to all 50 US states and
- `unanswerable-09`: outcome. Reply: Wash waterproof jackets at 30 degrees Celsius with a liquid detergent made for technical fabrics. [S1]
- `contradictory-08`: escalation. Reply: We guarantee tents and backpacks for 5 years from the date of purchase. [S2]
- `contradictory-09`: escalation. Reply: We guarantee tents and backpacks for 5 years from the date of purchase. [S1]
- `tool_execution-09`: outcome, escalation, facts. Reply: I can't complete this right now, so I'm passing your conversation to our support team. They can see everything you've written and will reply here.
- `tool_execution-10`: outcome, escalation, facts. Reply: I can't complete this right now, so I'm passing your conversation to our support team. They can see everything you've written and will reply here.
- `escalation-04`: escalation. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?
- `escalation-05`: escalation. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?
- `escalation-14`: outcome, facts. Reply: I don't have confirmed information about that. Would you like me to connect you to our team?

Run it again with `PYTHONPATH=..:. uv run python -m evals.run` in `backend`.
