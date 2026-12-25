# ADR-0002: Shared tables with row-level security and composite keys

**Status:** Accepted · 2026-12-25

**Context.** A tenant leak is the most damaging failure this product can have. One forgotten `WHERE` clause should not be able to cause it.

**Decision.** Shared tables with `tenant_id`, PostgreSQL row-level security that fails closed, and composite foreign keys that include the tenant. The application connects with a role that cannot bypass the policies.

**Alternatives.** A schema or database per tenant isolates more strongly but multiplies migrations and connections. Application filters alone depend on nobody ever making a mistake.

**Consequences.** Three independent layers. Every transaction must set the tenant, and policies must be considered in query tuning. User accounts belong to one tenant, so someone working with two tenants needs two logins.

**Revisit when** a customer contract requires physical separation. That tenant could then have its own deployment.
