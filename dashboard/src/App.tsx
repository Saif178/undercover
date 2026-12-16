import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { Scoreboard } from "./Scoreboard";
import { apiRequest as request, supabase, type Handler } from "./auth";
import type { SyntheticEvent } from "react";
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
  const [handler, setHandler] = useState<Handler | null>(null);
  const [authReady, setAuthReady] = useState(false);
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

  useEffect(() => {
    let active = true;
    void supabase.auth.getSession().then(async ({ data }) => {
      if (data.session) {
        try {
          const profile = await request<Handler>("/api/auth/me");
          if (active) setHandler(profile);
        } catch {
          await supabase.auth.signOut();
        }
      }
      if (active) setAuthReady(true);
    });
    const { data } = supabase.auth.onAuthStateChange((_event, session) => {
      if (!session) setHandler(null);
    });
    return () => {
      active = false;
      data.subscription.unsubscribe();
    };
  }, []);

  useInitialize(setClaims, setInstructions, setRun, setError, handler !== null);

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

  if (!authReady) {
    return (
      <main className="shell">
        <p>Checking sign-in…</p>
      </main>
    );
  }
  if (!handler) {
    return <SignIn onSignedIn={setHandler} />;
  }

  return (
    <main className="shell">
      <header className="top">
        <div>
          <p className="eyebrow">UNDERCOVER TRAVEL INSURANCE</p>
          <h1>Claims desk</h1>
          <p>Signed in as {handler.name}</p>
        </div>
        <div className="header-actions">
          <button
            className="pilot"
            onClick={() => {
              setPage(page === "claims" ? "scoreboard" : "claims");
            }}
          >
            {page === "claims" ? "Scoreboard" : "Claims"}
          </button>
          <button
            className="secondary"
            onClick={() => void supabase.auth.signOut()}
          >
            Sign out
          </button>
        </div>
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
              <ClaimDetailView
                selected={selected}
                act={act}
                canApproveOverLimit={handler.can_approve_over_limit}
              />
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
  enabled: boolean,
) {
  useEffect(() => {
    if (!enabled) return;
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
  }, [enabled, setClaims, setError, setInstructions, setRun]);
}

function SignIn({
  onSignedIn,
}: Readonly<{ onSignedIn: (handler: Handler) => void }>) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    const { error: signInError } = await supabase.auth.signInWithPassword({
      email,
      password,
    });
    if (signInError) {
      setMessage(`Sign-in failed: ${signInError.message}`);
      setBusy(false);
      return;
    }
    try {
      onSignedIn(await request<Handler>("/api/auth/me"));
    } catch {
      await supabase.auth.signOut();
      setMessage("This account is not set up as an UnderCover handler.");
    }
    setBusy(false);
  };
  return (
    <main className="shell">
      <section className="panel sign-in">
        <p className="eyebrow">UNDERCOVER TRAVEL INSURANCE</p>
        <h1>Handler sign-in</h1>
        <form onSubmit={(event) => void submit(event)}>
          <label>
            Email address
            <input
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
              }}
            />
          </label>
          <label>
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
              }}
            />
          </label>
          {message && (
            <p role="alert" className="error">
              {message}
            </p>
          )}
          <button type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );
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
