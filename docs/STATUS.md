# Status

The claims pilot is built. The backend seeds its SQLite claims queue from the operational data in `data/`; claim detail includes the policy, customer history, plan and policy wording. It does not load the evaluation set or claims manual.

The UnderCover Agent reviews claims through backend operations, records activity and a decision, and cannot pay. The dashboard shows the queue, claim evidence, agent activity, decision explanations and read-only instructions. It lets handlers sign off and record an approved payment. Payouts above $1,000 require sign-off; payouts of $1,000 or less do not. No real payments are made.

## Run the pilot

1. In the repository root, run `npm run dev` in PowerShell. This starts the backend at `http://localhost:8000` and dashboard at `http://localhost:5173`.
2. Open `http://localhost:5173` in a browser and select a claim.
3. Select **Start agent review** to run the configured model on that claim. Set `OPENROUTER_API_KEY` in `.env`; optionally set `MODEL_NAME` to use another OpenRouter model.
4. To work claims from the command line instead, keep the backend running and use a second terminal: `uv run -m agent` works all waiting claims in queue order, and `uv run -m agent CLM-1001` works one claim.
5. Review the agent's decision. Sign off on approved payouts over $1,000, then use **Record payment**. The pilot records the amount only; it does not send money.

The seeded SQLite database lives in memory and resets to the operational seed data when the backend restarts. Agent runs use an OpenRouter model and may incur API charges. The automated unit and browser tests use stubs and do not call a model.
