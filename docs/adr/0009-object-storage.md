# ADR-0009: SeaweedFS for local S3-compatible storage

**Status:** Accepted · 2026-12-25

**Context.** MinIO was the usual choice for local S3-compatible storage. Its open-source repository entered maintenance mode in December 2025 and was archived in 2026, so it is a poor base for a new project.

**Decision.** Use SeaweedFS locally and any managed S3-compatible service in the cloud, both through one `ObjectStorage` interface. Uploads and downloads pass through the API.

**Alternatives.** Garage is solid but AGPL-licensed. RustFS is close to MinIO but young. Storing files in PostgreSQL would bloat backups.

**Consequences.** Actively maintained and Apache-2.0 licensed. Less familiar than MinIO. Only basic put, get and delete are used, which keeps a swap easy.

**Confirmed.** The storage tests pass against SeaweedFS 4.59.
