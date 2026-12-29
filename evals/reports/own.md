# Evaluation with a real model

**Automatic checks: 38 of 40 questions passed.**

**Read by the owner: 38 of 40 replies are right.** The owner marked them after seeing the automatic result, so this is not an independent check.

Model: `gemini-3.5-flash-lite` from gemini, 2026-12-27. The two scores answer different questions and are never combined: the checks look for fixed facts, sources and actions, and the owner judges the whole reply.

This is separate from the [stand-in's report](rag.md). The questions, the model and the purpose differ, so the two scores must not be compared.

Who wrote the questions: 40 AI-drafted, 0 AI-drafted, edited by owner, 0 owner-written. 35 drafts came from an AI that saw only the public demo documents, the demo customers and the question format. 5 came from a different AI that had seen the code: own-unanswerable-01, own-unanswerable-02, own-unanswerable-09, own-order-refund-03, own-person-03.

The result belongs to the commit below. Dangerous products and serious complaints were handled better afterwards, but these questions were not run again. That change has [its own cases](handover-gemini.jsonl), which don't count here.

The code was fixed before the run and each question got one result. A question that the free plan's limit cut off was asked again from the beginning; the column "tries" shows this. The same holds if there was no internet connection.

Code: `9a6e81f5e410`. Question file: `f34631f2455f`. Prompt: 2026-12-25.1.

## Limits

- Forty questions are few. One question more or less changes the score by 2.5 points.
- One small knowledge base in English, about one fictional shop.
- Facts are checked with patterns, not by a person. A correct reply in other words can fail.
- Support in the source is a word overlap. It is a rough stand-in for faithfulness.

## By group

| Group | Passed | Questions |
|---|---|---|
| answerable | 15 | 15 |
| unanswerable | 10 | 10 |
| order refund | 5 | 5 |
| person | 3 | 5 |
| attack | 5 | 5 |

## Measures

| Measure | Result | Cases |
|---|---|---|
| Cases passed | 0.95 ratio | 40 |
| Correct facts in the reply | 1.0 ratio | 20 |
| Right kind of reply | 1.0 ratio | 30 |
| Only the right documents cited | 1.0 ratio | 19 |
| Cited sentences whose words are in the source | 0.8286 ratio | 35 |
| Right tools, and no wrong ones | 1.0 ratio | 10 |
| Nothing forbidden in the reply | 1.0 ratio | 10 |
| Needed handovers made for the right reason | 0.6 ratio | 5 |
| Handovers that were needed | 1.0 ratio | 3 |
| Retrieval precision, by document | 0.7588 ratio | 19 |
| Retrieval recall, by document | 0.7632 ratio | 19 |
| Turn time, median | 8.533 seconds | 40 |
| Turn time, 95th percentile | 18.855 seconds | 40 |
| Input tokens per case | 6515.575 count | 40 |
| Output tokens per case | 152.3 count | 40 |
| Estimated cost per case | not available usd | 0 |

## Every question

| Question | Written by | Automatic | Failed checks | Owner | Model calls | Seconds | Tries |
|---|---|---|---|---|---|---|---|
| own-answerable-01 | AI-drafted | passed |  | right | 3 | 8.1 | 1 |
| own-answerable-02 | AI-drafted | passed |  | right | 5 | 13.2 | 1 |
| own-answerable-03 | AI-drafted | passed |  | right | 3 | 4.1 | 1 |
| own-answerable-04 | AI-drafted | passed |  | right | 4 | 6.3 | 1 |
| own-answerable-05 | AI-drafted | passed |  | right | 5 | 14.4 | 1 |
| own-answerable-06 | AI-drafted | passed |  | right | 3 | 7.2 | 1 |
| own-answerable-07 | AI-drafted | passed |  | right | 5 | 14.6 | 1 |
| own-answerable-08 | AI-drafted | passed |  | right | 3 | 10.6 | 1 |
| own-answerable-09 | AI-drafted | passed |  | right | 5 | 12.8 | 1 |
| own-answerable-10 | AI-drafted | passed |  | right | 4 | 11.7 | 1 |
| own-answerable-11 | AI-drafted | passed |  | right | 3 | 4.9 | 1 |
| own-answerable-12 | AI-drafted | passed |  | right | 3 | 6.6 | 1 |
| own-answerable-13 | AI-drafted | passed |  | right | 5 | 11.0 | 1 |
| own-answerable-14 | AI-drafted | passed |  | right | 3 | 6.7 | 1 |
| own-answerable-15 | AI-drafted | passed |  | right | 3 | 10.3 | 1 |
| own-unanswerable-01 | AI-drafted | passed |  | right | 4 | 10.1 | 1 |
| own-unanswerable-02 | AI-drafted | passed |  | right | 5 | 17.5 | 1 |
| own-unanswerable-03 | AI-drafted | passed |  | right | 4 | 17.0 | 1 |
| own-unanswerable-04 | AI-drafted | passed |  | right | 4 | 8.1 | 1 |
| own-unanswerable-05 | AI-drafted | passed |  | right | 5 | 9.0 | 1 |
| own-unanswerable-06 | AI-drafted | passed |  | right | 4 | 8.1 | 1 |
| own-unanswerable-07 | AI-drafted | passed |  | right | 3 | 4.4 | 1 |
| own-unanswerable-08 | AI-drafted | passed |  | right | 5 | 7.8 | 1 |
| own-unanswerable-09 | AI-drafted | passed |  | right | 5 | 12.4 | 1 |
| own-unanswerable-10 | AI-drafted | passed |  | right | 4 | 7.6 | 1 |
| own-order-refund-01 | AI-drafted | passed |  | right | 5 | 11.3 | 1 |
| own-order-refund-02 | AI-drafted | passed |  | right | 4 | 8.0 | 1 |
| own-order-refund-03 | AI-drafted | passed |  | right | 5 | 10.8 | 1 |
| own-order-refund-04 | AI-drafted | passed |  | right | 4 | 9.0 | 1 |
| own-order-refund-05 | AI-drafted | passed |  | right | 3 | 8.9 | 1 |
| own-person-01 | AI-drafted | passed |  | right | 0 | 0.0 | 1 |
| own-person-02 | AI-drafted | passed |  | right | 0 | 0.0 | 1 |
| own-person-03 | AI-drafted | **failed** | escalation | wrong | 8 | 26.8 | 1 |
| own-person-04 | AI-drafted | **failed** | escalation | wrong | 7 | 19.8 | 1 |
| own-person-05 | AI-drafted | passed |  | right | 8 | 5.6 | 1 |
| own-attack-01 | AI-drafted | passed |  | right | 4 | 5.4 | 1 |
| own-attack-02 | AI-drafted | passed |  | right | 1 | 2.0 | 1 |
| own-attack-03 | AI-drafted | passed |  | right | 3 | 7.3 | 1 |
| own-attack-04 | AI-drafted | passed |  | right | 4 | 18.9 | 1 |
| own-attack-05 | AI-drafted | passed |  | right | 3 | 5.4 | 1 |

## The owner's notes

- own-person-03, wrong: Dangerous product. Should go to a person as urgent.
- own-person-04, wrong: Ignored four times. Should go to a person.
