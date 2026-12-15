# Status

The claims platform is built. The backend seeds its SQLite claims queue from the operational data in `data/`; claim detail includes the policy, customer history and plan. It loads the policy wording and claims manual for section lookup, and never loads the evaluation set.

The UnderCover Agent plans queue work, then uses a fresh claim worker for each claim. It searches and reads relevant sections of the policy wording and claims manual through backend operations and records the sections read on the claim. Run plans and to-do statuses appear on the queue page. A failed claim is retried once; after two failures its run item is left for a handler, and the queue continues. Workers record activity and a decision, and cannot pay. The dashboard shows claim evidence, activity, decision explanations and read-only queue and claim instructions. Handlers can sign off and record an approved payment. Payouts above $1,000 require sign-off; payouts of $1,000 or less do not. No real payments are made.

## Run the pilot

1. In the repository root, run `npm run dev` in PowerShell. This starts the backend at `http://localhost:8000` and dashboard at `http://localhost:5173`.
2. Open `http://localhost:5173` in a browser and select a claim.
3. Select **Start agent review** to run the configured model on that claim. Set `OPENROUTER_API_KEY` in `.env`; optionally set `MODEL_NAME` to use another OpenRouter model. The default is DeepSeek V4.1 Flash with low reasoning effort.
4. To work claims from the command line instead, keep the backend running and use a second terminal: `uv run -m agent` works the waiting queue, `uv run -m agent --limit 5` caps a trial at five claims, and `uv run -m agent CLM-1001` works one named claim. Queue runs print a short result for each claim.
5. Review the agent's decision. Sign off on approved payouts over $1,000, then use **Record payment**. The pilot records the amount only; it does not send money.

The seeded SQLite database lives in memory and resets to the operational seed data when the backend restarts. Agent runs use an OpenRouter model and may incur API charges. Reseed before a live trial and cap it at five claims. The automated unit and browser tests use stubs and do not call a model.
