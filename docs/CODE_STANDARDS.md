# Code standards

1. Keep it simple, do not overcomplicate.
2. Comments only when necessary.
3. Be concise: a short README and no emojis.
4. IMPORTANT: avoid overly defensive code. Handle exceptions only when necessary.
5. Use uv: ALWAYS `uv run`, NEVER `python3`.
6. TypeScript: strict mode, never `any`.
7. Keep the backend as the source of truth; the agent reads and changes claims only through backend operations.
8. Keep each claim in its own durable graph thread so sign-off and restart recovery stay isolated.
9. Keep each process's database connection pool at four connections or fewer.
10. The dispatcher is a no-model LangGraph fan-out. Apply concurrency at the graph invocation and use `RetryPolicy` for model rate limits and timeouts.
11. Record model cost and token usage from provider replies, and measure active claim work separately from run wall time.
12. Keep run summaries deterministic and derive them from saved claim records.
13. Store evaluation labels separately from claims and never expose the answer key to claim operations or the agent service.
