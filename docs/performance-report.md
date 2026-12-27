# Performance report

Measured on 2026-12-25 on one Windows computer with 16 logical processors. The load generator, databases, application and unrelated programs shared it, and memory was short. Treat the numbers as a rough indication, not as capacity.

The model was the stand-in with 1 second added per call. A real model was measured only for speed, one question at a time, on 2026-12-27 (NFR-3 below). Its cost was not measured.

## Against the targets

| Target | Result | Met |
|---|---|---|
| NFR-1 Staff pages: 95% under 0.2 s at 50 requests per second | 0.99 s (median 0.035 s); 0.31 s in the run before | **No** |
| NFR-2 Search: 95% under 0.5 s with 50,000 passages | 0.65 s, measured with only 23 passages | **No** |
| NFR-3 Reply: 95% under 12 s | 18.9 s (median 8.5 s) with `gemini-3.5-flash-lite` on the free tier, 40 questions one after another, retries included. 5.8 s (median 4.1 s) with the stand-in | **No** |
| NFR-4 100 customers chatting at the same time | No failed request and no missing reply | Yes |

## Load test

One API process and one worker with 20 parallel turns. 100 customers each keep a live stream open, read for 15 to 30 seconds and ask again, for 75 seconds. Then staff pages are read at 50 requests per second for 30 seconds. Data: [performance.json](../evals/reports/performance.json). Run it again in `backend` with `PYTHONPATH=..:. uv run python -m evals.load`.

**What the test found.** The first runs failed: the API ran out of database connections. Half of the 20 connections were closed after each use and opened again, and every request held its connection while it waited for Redis. Now 20 connections stay open, and the rate limit is checked before a connection is taken. If all are busy, the API answers 503 with a time to retry, and live streams stay open.

## Search

| Method, 50,000 synthetic passages | Finds the true best 40 | Median | 95% under |
|---|---|---|---|
| Large organization (40,000), exact | 100% | 342 ms | 636 ms |
| Large organization, index | 99.9% | 8 ms | 13 ms |
| Small organization (500), exact | 100% | 13 ms | 20 ms |
| Small organization, index | 68.7% | 96 ms | 154 ms |

So organizations with up to 5,000 passages use the exact search and larger ones the index. This covers the vector step only. The complete search on the 23 demo passages, with both models on the processor, took 363 ms (median) and 649 ms (95%). An earlier run on a busier computer took 591 and 819 ms. Ranking 12 passages takes most of it.

## Next steps

1. Repeat on a computer that does nothing else, with the load generator on a second one.
2. If search is still too slow, rank fewer passages or use a graphics processor or a hosted ranking model.
3. If staff pages are still too slow, run two API processes.
