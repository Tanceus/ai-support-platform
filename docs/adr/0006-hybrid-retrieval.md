# ADR-0006: Hybrid retrieval in PostgreSQL with local models

**Status:** Accepted · 2026-12-25

**Context.** Support questions mix meaning ("it never turned up") with exact terms ("NW-1042", "Gold plan"). Tenant and visibility filters must apply to every search.

**Decision.** pgvector plus PostgreSQL full-text search, fused by reciprocal rank, then a cross-encoder. Defaults are `bge-small-en-v1.5` and `ms-marco-MiniLM-L-6-v2`, both small enough for CPU. They run as ONNX models through `fastembed`, which avoids a PyTorch installation.

**Alternatives.** A dedicated vector database adds a second place to enforce isolation and keep in sync. A hosted embedding API sends all documents to another company.

**Consequences.** One data store and one isolation model. PostgreSQL ranking is not true BM25, so keyword quality may be lower; the evaluation compares each stage to check that it earns its place. The models make the worker image large. English only.

**Measured.** On 34 labelled questions the right section is among the first six results for 100% of them. Semantic search alone does as well as the full pipeline on this small set; keyword search alone finds 76%. The reranker is kept because its score is what separates answerable from unanswerable questions. With 50,000 chunks, an exact scan is used for tenants with up to 5,000 chunks and the vector index above that, because the index found only 69% of the right chunks for a 500-chunk tenant. See [vector-search.json](../../evals/reports/vector-search.json) and [retrieval.json](../../evals/reports/retrieval.json).

**Revisit when** retrieval misses its recall or latency target.
