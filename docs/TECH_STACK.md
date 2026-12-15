# Tech stack

- `backend/`: FastAPI and SQLAlchemy Core. SQLite is used when `DATABASE_URL` is absent; Supabase Postgres is used when it is present, with application and checkpoint tables in the `undercover` schema. Each process uses at most four pooled backend connections. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. The payout operation applies the rules and approval limit from company settings. The payment operation takes the amount and remains guarded by the backend.
- `agent/`: The queue dispatcher stays on LangChain `create_agent`; each claim runs as a hand-written synchronous LangGraph with a Postgres checkpointer and synchronous step durability. The graph can pause for handler sign-off and resume its thread. Langfuse traces group work by claim and thread. The queue planner orders claims and can cap a run; workers reach claim data and selected policy/manual sections only through backend APIs. The default model is `deepseek/deepseek-v4.1-flash` with low reasoning effort. `MODEL_NAME` overrides the default, such as `openrouter/free`.
- `agent/service.py`: the separate agent service. It listens on port 8002 by default; `UNDERCOVER_AGENT` sets the backend's service URL.
- `dashboard/`: React, Vite and TypeScript.
- `e2e/`: Playwright tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. Runtime settings are loaded from `.env`: `OPENROUTER_API_KEY`, optional `DATABASE_URL`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_BASE_URL`.
