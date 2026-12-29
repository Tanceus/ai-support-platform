# Test report

Run on 2026-12-25 on Windows with PostgreSQL, Redis and file storage in Docker. These results are from the developer's computer. The CI workflow on GitHub also passes: style, types, all tests with at least 85% coverage, the short evaluation, and building, starting and smoke-testing the Docker system.

| Check | Result |
|---|---|
| Backend tests | 307 passed, 0 failed, in one run on 2026-12-28. On 2026-12-25 it was 139. The other rows are from 2026-12-25. |
| Coverage, lines and branches together | 87% (target 85%) |
| Coverage of sign-in, tenancy, tools and approvals | 84% to 96%, tool catalogue 80%. **The target of 95% was missed.** |
| Types (mypy strict, TypeScript) | No errors |
| Style (Ruff, ESLint) | No errors |
| Module boundaries (4 rules) | Kept |
| Frontend tests | 13 passed |
| Smoke test of the Docker system | 7 of 7 |
| Backup restored into a separate database | Same row counts, tenant isolation active, 12 s |
| Known vulnerabilities, frontend packages | 0 |
| Known vulnerabilities, Python packages | 1: Pillow 13.0.0, CVE-2026-137940, no fixed version listed. The search-model library brings it in. The platform opens no images. |

The tests use a real database with the same limited roles as production. Search models are replaced by simple ones, and the AI by the stand-in. The real search models are used in the [evaluation](../evals/reports/rag.md).

## Not covered

- **A real AI model.** Requests to Claude and its replies are tested against a fake client only.
- **Browser tests that run by themselves.** The screens were checked by hand in a browser.
- **Accessibility.** Labels and keyboard use were considered in the code, but no automatic check or screen reader test was done.
- **The restart loop of the worker** (`runner.py`, 56%). Claiming, retrying and recovering jobs is tested; the endless loop around it only runs in Docker.
- **Container image scan**, and losing PostgreSQL while running.

More: [security tests](security-report.md), [performance](performance-report.md).
