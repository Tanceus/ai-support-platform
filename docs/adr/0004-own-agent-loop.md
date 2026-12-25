# ADR-0004: Our own bounded agent loop behind a provider interface

**Status:** Accepted · 2026-12-25

**Context.** The product must keep providers interchangeable, pause for human approval, check every tool call and run without a paid API.

**Decision.** Write a small explicit loop on top of an `LLMProvider` interface. Ship two providers: Claude through the official Python SDK, and a deterministic mock.

**Alternatives.**
- A hosted agent service (such as Claude Managed Agents) removes loop code, but ties the core to one vendor, is in beta, and keeps conversation history outside our tenant boundary.
- An agent framework adds abstraction over the part we most need to audit.
- The SDK's tool runner is a good fit for simpler cases, but approval gates and per-step records are easier to verify in our own loop.

**Consequences.** Full control and testability. We must track provider changes ourselves; contract tests cover them. Provider-specific features such as native citations are not used, so source checking is ours. Claude's native citations also cannot be combined with its structured JSON output, which we rely on.

**Revisit when** loop maintenance outweighs the control it gives.
