# Tech stack

- `backend/`: FastAPI and SQLite. Every API operation has an `operation_id`, a one-line docstring and no optional inputs. Paying a claim is a separate operation that takes the amount.
- `agent/`: A queue dispatcher and fresh LangChain `create_agent` claim worker on OpenRouter. The dispatcher plans claim order and can cap a run; workers reach claim data and selected policy/manual sections only through backend APIs. The default is `deepseek/deepseek-v4.1-flash` with low reasoning effort. `MODEL_NAME` overrides the default, such as `openrouter/free`.
- `dashboard/`: React, Vite and TypeScript.
- `e2e/`: Playwright tests.
- `data/`: the business data the backend starts from. The agent never sees `data/evals/`, which holds the answer key.

Python 3.12 with uv, all in the root `pyproject.toml`. Node 26. The OpenRouter key is `OPENROUTER_API_KEY` in `.env`.
