# ADR-0007: The AI can request refunds but never execute them

**Status:** Accepted · 2026-12-25

**Context.** Prompt injection cannot be fully prevented, so a sensitive action must stay safe even when the model is fooled.

**Decision.** The refund tool only creates an approval. The amount comes from the order, not the model. A human decides, a database constraint requires that decision, and a separate job executes the exact stored payload with an idempotency key after re-checking the order.

**Alternatives.** Automatic refunds under a small limit would raise the automation rate, but would let an attacker collect many small refunds.

**Consequences.** Every refund needs staff time and is slower. In return there is a named person behind each one.

**Revisit when** there is real approval data. If small refunds are almost always approved, a capped automatic path with fraud checks could be proposed to finance.
