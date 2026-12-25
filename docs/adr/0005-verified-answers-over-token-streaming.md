# ADR-0005: Show verified answers instead of streaming words

**Status:** Accepted · 2026-12-25

**Context.** Chat products usually stream text as it is generated. Our answers are checked after generation for sources, facts and support.

**Decision.** Stream progress events, then deliver the complete answer after it passes verification.

**Alternatives.** Streaming and then retracting a wrong refund promise is worse than a short wait, because the customer has already read it. Streaming only low-risk answers needs a risk classifier that can itself be wrong.

**Consequences.** Customers wait longer before the first words. Progress events make the wait understandable, and latency is measured as a first-class metric.

**Revisit when** measured p95 latency exceeds the 12-second target after tuning.
