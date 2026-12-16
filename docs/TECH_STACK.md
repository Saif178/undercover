# Tech stack

- `backend/`: FastAPI and SQLAlchemy Core. SQLite is used when `DATABASE_URL` is absent; Supabase Postgres is used when it is present, with application and checkpoint tables in the `undercover` schema. Each process uses at most four pooled backend connections. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. The payout operation applies the rules and approval limit from company settings. The payment operation takes the amount and remains guarded by the backend.
- `agent/`: `agent/dispatcher.py` is a no-model LangGraph fan-out dispatcher. It orders waiting and in-progress claims oldest submitted first and caps worker concurrency at N. Each claim runs in its own hand-written synchronous LangGraph with a per-thread Postgres checkpointer and synchronous step durability; claim savers use a process-shared psycopg pool capped at four connections. Claims pause for handler sign-off and resume on the same thread. Evaluations use the same dispatcher and claim graph on isolated copies. Langfuse traces retain separate claim sessions and are tagged with their dispatch or evaluation ID. The default model is `openai/gpt-6-luna` with low reasoning effort. `MODEL_NAME` overrides the default and runs with no reasoning effort set.
- `agent/service.py`: the separate agent service. It listens on port 8002 by default; `UNDERCOVER_AGENT` sets the backend's service URL.
- `dashboard/`: React, Vite and TypeScript.
- `e2e/`: Playwright tests.
- `data/`: the business data the backend starts from. The backend seeds held-out claims and handler decisions into separate tables; claim operations and the agent service cannot read the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. Runtime settings are loaded from `.env`: `OPENROUTER_API_KEY`, optional `DATABASE_URL`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_BASE_URL`.
