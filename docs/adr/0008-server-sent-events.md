# ADR-0008: Server-Sent Events for live updates

**Status:** Accepted · 2026-12-25

**Context.** Customers and agents need live updates. All input already goes through ordinary requests.

**Decision.** Server-Sent Events, read with `fetch` so that the access token stays in a header and out of the URL. Redis distributes events between API processes.

**Alternatives.** WebSockets support two-way traffic we do not need, and require separate authentication, rate limiting and proxy setup.

**Consequences.** Simple, and works through ordinary proxies with buffering turned off. Events are only hints: clients re-read messages from the API, so a lost event is harmless. The connection closes when the token expires and the client reconnects.

**Revisit when** typing indicators or co-browsing are needed.
