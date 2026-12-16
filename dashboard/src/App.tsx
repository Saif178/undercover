import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { Scoreboard } from "./Scoreboard";
import { ClaimDetailView } from "./ClaimDetailView";
import "./style.css";

interface Claim {
  claim_id: string;
  summary: string;
  status: string;
  evaluation_id?: string;
  amount_claimed: number;
  story: string;
  items: { description: string; amount: number }[];
  documents: { name: string; content: string }[];
  activity: string[];
  decision: { decision: string; payout: number; reason: string } | null;
  paid_amount: number | null;
  paid_at?: string | null;
  paid_by?: string | null;
  signed_off_at?: string | null;
  signed_off: boolean;
  evidence_read?: string[];
}

export interface Detail extends Claim {
  policy: {
    plan: string;
    purchased_on: string;
    add_ons: string[];
    travelers: string[];
    trip: {
      destination: string;
      departs_on: string;
      returns_on: string;
      trip_cost: number;
    };
  };
  customer: {
    name: string;
    previous_claims: {
      claim_id: string;
      filed_on: string;
      summary: string;
      outcome: string;
      amount_paid: number;
    }[];
  };
  policy_wording: string;
}

interface Run {
  run_id: string;
  status: string;
  summary: string;
  model_cost?: number;
  work_seconds?: number;
  items: { claim_id: string; description: string; status: string }[];
}

async function request<T>(
  path: string,
  init?: { method?: "POST"; body?: string },
): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json" },
  });
  if (!response.ok) {
    const body = (await response.json()) as { detail?: string };
    throw new Error(body.detail ?? "Request failed");
  }
  return (await response.json()) as T;
}

const money = (amount: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    amount,
  );

export function App() {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [selected, setSelected] = useState<Detail | null>(null);
  const [instructions, setInstructions] = useState({ claim: "" });
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState("");
  const [page, setPage] = useState<"claims" | "scoreboard">("claims");
  const loadQueue = async (): Promise<void> => {
    setClaims(await request<Claim[]>("/api/claims"));
  };
  const loadDetail = async (claimId: string): Promise<void> => {
    setSelected(await request<Detail>(`/api/claims/${claimId}`));
  };

  const loadRun = async (): Promise<void> => {
    setRun(await request<Run | null>("/api/runs/current"));
  };

  useInitialize(setClaims, setInstructions, setRun, setError);

  const selectedId = selected?.claim_id;
  useLiveUpdates(setClaims, setRun, selectedId, setSelected);

  const act = async (operation: string, body?: object) => {
    if (!selected) return;
    setError("");
    try {
      await request(`/api/claims/${selected.claim_id}/${operation}`, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      });
      await Promise.all([
        loadQueue(),
        loadDetail(selected.claim_id),
        loadRun(),
      ]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The request failed.");
    }
  };

  const startDispatch = async (selectedConcurrency: number): Promise<void> => {
    setError("");
    try {
      await request("/api/dispatch", {
        method: "POST",
        body: JSON.stringify({ concurrency: selectedConcurrency }),
      });
      await loadRun();
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "Could not start dispatch.",
      );
    }
  };

  return (
    <main className="shell">
      <header className="top">
        <div>
          <p className="eyebrow">UNDERCOVER TRAVEL INSURANCE</p>
          <h1>Claims desk</h1>
        </div>
        <button
          className="pilot"
          onClick={() => {
            setPage(page === "claims" ? "scoreboard" : "claims");
          }}
        >
          {page === "claims" ? "Scoreboard" : "Claims"}
        </button>
      </header>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {page === "scoreboard" ? (
        <Scoreboard
          onOpenClaim={(claimId) => {
            setPage("claims");
            void loadDetail(claimId);
          }}
        />
      ) : (
        <div className="workspace">
          <section className="panel queue" aria-label="Claims queue">
            <div className="section-head">
              <div>
                <p className="eyebrow">WORK QUEUE</p>
                <h2>Claims</h2>
              </div>
              <span className="count">{claims.length}</span>
            </div>
            <div className="claim-list">
              {claims.map((claim) => (
                <button
                  className={`claim-row ${selected?.claim_id === claim.claim_id ? "active" : ""}`}
                  key={claim.claim_id}
                  onClick={() => {
                    void loadDetail(claim.claim_id);
                  }}
                >
                  <span>
                    <strong>{claim.claim_id}</strong>
                    <span className="summary">{claim.summary}</span>
                  </span>
                  <span className={`status ${claim.status}`}>
                    {claim.status.replaceAll("_", " ")}
                  </span>
                </button>
              ))}
            </div>
            <RunPlanView
              run={run}
              startDispatch={(value) => {
                void startDispatch(value);
              }}
            />
          </section>
          <section className="detail-column">
            {selected ? (
              <ClaimDetailView selected={selected} act={act} />
            ) : (
              <div className="panel empty">
                <p className="eyebrow">CLAIM DETAILS</p>
                <h2>Select a claim</h2>
                <p>
                  Choose a claim from the queue to review its story, documents
                  and agent activity.
                </p>
              </div>
            )}{" "}
            <section className="panel instructions">
              <p className="eyebrow">CLAIM AGENT INSTRUCTIONS Â· READ ONLY</p>
              <pre>{instructions.claim}</pre>
            </section>
          </section>
        </div>
      )}
    </main>
  );
}

function useInitialize(
  setClaims: Dispatch<SetStateAction<Claim[]>>,
  setInstructions: Dispatch<SetStateAction<{ claim: string }>>,
  setRun: Dispatch<SetStateAction<Run | null>>,
  setError: Dispatch<SetStateAction<string>>,
) {
  useEffect(() => {
    void (async () => {
      try {
        const [queue, data, currentRun] = await Promise.all([
          request<Claim[]>("/api/claims"),
          request<{ claim_instructions: string }>("/api/instructions"),
          request<Run | null>("/api/runs/current"),
        ]);
        setClaims(queue);
        setInstructions({ claim: data.claim_instructions });
        setRun(currentRun);
      } catch {
        setError("Could not connect to the claims service.");
      }
    })();
  }, [setClaims, setError, setInstructions, setRun]);
}

function useLiveUpdates(
  setClaims: Dispatch<SetStateAction<Claim[]>>,
  setRun: Dispatch<SetStateAction<Run | null>>,
  selectedId: string | undefined,
  setSelected: Dispatch<SetStateAction<Detail | null>>,
) {
  useEffect(() => {
    const refreshQueueAndRun = async (): Promise<void> => {
      try {
        const [queue, currentRun] = await Promise.all([
          request<Claim[]>("/api/claims"),
          request<Run | null>("/api/runs/current"),
        ]);
        setClaims(queue);
        setRun(currentRun);
      } catch {
        return;
      }
    };
    const timer = window.setInterval(() => {
      void refreshQueueAndRun();
    }, 1500);
    return () => {
      window.clearInterval(timer);
    };
  }, [setClaims, setRun]);

  useEffect(() => {
    if (!selectedId) return;
    const refreshDetail = async (): Promise<void> => {
      try {
        setSelected(await request<Detail>(`/api/claims/${selectedId}`));
      } catch {
        return;
      }
    };
    const timer = window.setInterval(() => {
      void refreshDetail();
    }, 1500);
    return () => {
      window.clearInterval(timer);
    };
  }, [selectedId, setSelected]);
}

function RunPlanView({
  run,
  startDispatch,
}: Readonly<{
  run: Run | null;
  startDispatch: (concurrency: number) => void;
}>) {
  const [concurrency, setConcurrency] = useState(3);
  return (
    <div className="run-plan" aria-label="Current agent run">
      <h3>Dispatch</h3>
      <label>
        Claim agents at once
        <input
          aria-label="Claim agents at once"
          type="number"
          min={1}
          max={25}
          value={concurrency}
          onChange={(event) => {
            setConcurrency(
              Math.max(1, Math.min(25, Number(event.target.value))),
            );
          }}
        />
      </label>
      <button
        onClick={() => {
          startDispatch(concurrency);
        }}
        disabled={run?.status === "in_progress"}
      >
        Start dispatch
      </button>
      {run && (
        <>
          {run.summary && <p>{run.summary}</p>}
          {run.model_cost !== undefined && (
            <p>Model cost: {money(run.model_cost)}</p>
          )}
          {run.work_seconds !== undefined && (
            <p>Work time: {run.work_seconds.toFixed(1)} seconds</p>
          )}
          <ol>
            {run.items.map((item) => (
              <li key={item.claim_id}>
                <span>
                  {item.claim_id}: {item.description}
                </span>
                <span className={`status ${item.status}`}>
                  {item.status.replaceAll("_", " ")}
                </span>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}
