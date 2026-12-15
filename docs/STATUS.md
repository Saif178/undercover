# Status

The claims platform uses SQLAlchemy Core for SQLite and Supabase Postgres. It seeds the claims queue from operational files in `data/`; claim detail includes the policy, customer history and plan. It loads the policy wording and claims manual for section lookup, and never loads the evaluation set. With `DATABASE_URL` set, application records and LangGraph checkpoints use the Supabase session pooler in the `undercover` schema. Without it, the backend uses an in-memory SQLite database, including in tests.

The UnderCover Agent plans queue work with `create_agent` and works each claim in a hand-written LangGraph. It searches and reads relevant sections of the policy wording and claims manual through backend operations and records the sections read on the claim. The backend payout operation applies company payout rules. The graph saves every step, waits with an interrupt for sign-off on payouts above the configured limit, and pays every approval through the guarded backend operation. Sign-off records its handler and time; the claim returns to in progress while the agent resumes. A failed claim starts a fresh attempt; after two failures its run item is left for a handler, and the queue continues. A stopped claim or run is resumed on the next queue run. Langfuse groups traces by claim and thread. The dashboard shows claim evidence, activity, decision explanations, payment details and read-only queue and claim instructions. No real payments are made.

## Run the pilot

1. Put your OpenRouter key in `.env`. For durable state, add the Supabase session pooler connection as `DATABASE_URL`; for tracing, add `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_BASE_URL`.
2. To reset the operational queue on Supabase, run `uv run --env-file .env python -c "from backend.main import seed; seed()"` from the repository root before a live trial. SQLite reseeds on backend restart.
3. In the repository root, run `npm run dev` in PowerShell. This starts the backend at `http://localhost:8000`, dashboard at `http://localhost:5173` and agent service at `http://127.0.0.1:8002`. Set `UNDERCOVER_AGENT` to change the service address.
4. Open `http://localhost:5173` in a browser and select a claim.
5. Select **Start agent review** to run the configured model on that claim. Optionally set `MODEL_NAME` to use another OpenRouter model. The default is DeepSeek V4.1 Flash with low reasoning effort.
6. To work claims from the command line instead, keep the backend and agent service running and use a second terminal: `uv run -m agent` works the waiting queue, `uv run -m agent --limit 5` caps a trial at five new claims, and `uv run -m agent CLM-1001` works one named claim. A queue run first resumes stopped claim threads. Queue runs print a short result for each claim.
7. Review the agent's decision. Sign off on an over-limit approval in the dashboard; the agent resumes and records payment with the handler and time. The pilot records the amount only; it does not send money.

Agent runs use an OpenRouter model and may incur API charges. Before any real-model trial, reseed the database and cap the run at five claims. Automated tests use model and agent-service stubs; they do not call OpenRouter, Supabase or Langfuse. E2E tests use a stand-in agent service on port 8003.
