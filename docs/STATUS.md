# Status

The claims platform uses SQLAlchemy Core with SQLite by default and Supabase Postgres when `DATABASE_URL` is set. `npm run seed` rebuilds operational records, seeds held-out claims and answer-key rows into separate tables, and clears dispatch and evaluation history. Claim operations and the agent service do not return handler labels. Evaluation copies are separate claim records hidden from the operational queue.

The UnderCover Agent uses `openai/gpt-6-luna` with low reasoning effort by default. `MODEL_NAME` selects another model with no reasoning effort. OpenRouter token usage and cost are recorded per model reply. Claim work duration excludes time between an approval pause and its resume. The no-model dispatcher works waiting and in-progress claims oldest submitted first with N independent claim agents. Each claim has its own durable graph thread and Langfuse session, tagged with its dispatch or evaluation ID. A process uses a shared four-connection checkpointer pool.

The dispatcher retries model rate limits and timeouts from the last saved claim step; an exhausted claim stays in progress for a later dispatch. Other failures get one fresh attempt in the same dispatch, with a second failure left for a handler. The dashboard starts one dispatch or evaluation at a time, shows item status, run summaries and cost/time, and provides a Scoreboard for full and `tiny` evaluations on either labelled set. Evaluation claims cannot be signed off, and held approvals count as finished evaluation results. Real payments are not made.

Handlers sign in with Supabase Auth. The backend verifies each access token against the project's public JWKS and resolves the handler from the seeded handler records. Handler-triggered work, dispatches, evaluations and payout sign-off require a valid handler session; service operations used by the claim agent remain open. Dana Whitfield can sign off over-limit approvals. Marcus Oyelaran and Priya Raman cannot. Sign-off records the authenticated handler's name. Automated browser checks use a local Auth stand-in and do not call Supabase.

## Run the platform on Windows

1. Put `OPENROUTER_API_KEY` in `.env`. For durable state, add the Supabase session-pooler `DATABASE_URL`. For tracing, add `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_BASE_URL`.
2. Rebuild local or Supabase data with `npm run seed` from the repository root. This clears prior run and evaluation results.
3. Run `npm run dev` in PowerShell. It starts the backend at `http://localhost:8000`, dashboard at `http://localhost:5173` and agent service at `http://127.0.0.1:8002`. Set `UNDERCOVER_AGENT` to change the service address.
4. Open `http://localhost:5173`. On the Claims page, choose a concurrency from 1 to 25 (3 by default) and start a dispatch. Open a claim to review its decision, evidence and activity. Sign off on an over-limit approval; the agent resumes and records the payment amount.
5. Open Scoreboard to run an evaluation on the evaluation set or held-out set, using all claims or the five `tiny` claims. Compare decisions, payouts, mistake cost, cost and time per claim, and whole-run time.
6. To work one named claim from a second terminal, keep the backend and agent service running and use `uv run -m agent CLM-1001`. The command-line agent does not start queue dispatches.

## Checks and live runs

Automated tests use model and agent-service stubs; they do not call OpenRouter, Supabase or Langfuse. E2E tests use the agent stand-in on port 8003. Before a real-model dispatch or evaluation, run `npm run seed` once. Start with N=3; the full concurrency trial uses N=25 and compares each claim's active time and the whole-run duration. For Supabase trials, keep the process pool cap at four and check that `pg_stat_activity` stays at or below 12 `postgres` connections across the processes. Confirm Langfuse can find dispatch traces by run tag while preserving separate claim sessions.
