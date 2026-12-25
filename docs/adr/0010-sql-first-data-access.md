# ADR-0010: SQL first, without ORM models

**Status:** Accepted · 2026-12-25

**Context.** The design depends on PostgreSQL features that ORM models describe badly: forced row-level security, composite tenant keys, partial unique indexes, `SKIP LOCKED`, vector and full-text search. Keeping models and migrations in step would mean two definitions of the same schema.

**Decision.** Plain SQL migrations, run by Alembic, define the schema. Queries are written as SQL with bound parameters through SQLAlchemy's async connection. Small helpers cover inserts, paging and the tenant transaction.

**Alternatives.** SQLAlchemy ORM models would give generated migrations and typed rows, but the security-relevant parts would still be hand-written SQL.

**Consequences.** What runs in the database is what the code shows. Rows are dictionaries, so mypy does not check column names; integration tests against a real database must cover every query. The linter reports SQL built from strings, and each exception is marked in the code and joins only constants.

**Revisit when** column-name mistakes start to reach review.
