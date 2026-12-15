import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import "./style.css";

interface Claim {
  claim_id: string;
  summary: string;
  status: string;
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

interface Detail extends Claim {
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
  const [instructions, setInstructions] = useState({ queue: "", claim: "" });
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState("");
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
    void (async () => {
      try {
        const [queue, data, currentRun] = await Promise.all([
          request<Claim[]>("/api/claims"),
          request<{
            queue_instructions: string;
            claim_instructions: string;
          }>("/api/instructions"),
          request<Run | null>("/api/runs/current"),
        ]);
        setClaims(queue);
        setInstructions({
          queue: data.queue_instructions,
          claim: data.claim_instructions,
        });
        setRun(currentRun);
      } catch {
        setError("Could not connect to the claims service.");
      }
    })();
  }, []);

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

  return (
    <main className="shell">
      <header className="top">
        <div>
          <p className="eyebrow">UNDERCOVER TRAVEL INSURANCE</p>
          <h1>Claims desk</h1>
        </div>
        <span className="pilot">Pilot</span>
      </header>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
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
          <RunPlanView run={run} />
        </section>
        <section className="detail-column">
          {selected ? (
            <article className="panel claim-detail">
              <div className="section-head">
                <div>
                  <p className="eyebrow">
                    {selected.claim_id} · {selected.policy.plan}
                  </p>
                  <h2>{selected.summary}</h2>
                </div>
                <span className={`status ${selected.status}`}>
                  {selected.status.replaceAll("_", " ")}
                </span>
              </div>
              <p>{selected.story}</p>
              <PolicyContext selected={selected} />
              <h3>
                Claimed items{" "}
                <span className="amount">{money(selected.amount_claimed)}</span>
              </h3>
              <ul>
                {selected.items.map((item) => (
                  <li key={item.description}>
                    {item.description}
                    <span>{money(item.amount)}</span>
                  </li>
                ))}
              </ul>
              <h3>Documents</h3>
              <ul>
                {selected.documents.map((doc) => (
                  <li key={doc.name}>
                    <details>
                      <summary>{doc.name}</summary>
                      <p>{doc.content}</p>
                    </details>
                  </li>
                ))}
              </ul>
              <details className="wording">
                <summary>Read policy wording</summary>
                <pre>{selected.policy_wording}</pre>
              </details>
              <h3>Agent activity</h3>
              <SectionReads evidence={selected.evidence_read ?? []} />
              <ol className="activity">
                {selected.activity.map((item, index) => (
                  <li key={`${item}-${String(index)}`}>{item}</li>
                ))}
              </ol>
              {selected.decision && (
                <div className="decision">
                  <p className="eyebrow">
                    AGENT DECISION · {selected.decision.decision.toUpperCase()}
                  </p>
                  <h3>
                    {selected.decision.decision === "approve"
                      ? money(selected.decision.payout)
                      : "No payment"}
                  </h3>
                  <p>{selected.decision.reason}</p>
                </div>
              )}
              <ClaimActions selected={selected} act={act} />
            </article>
          ) : (
            <div className="panel empty">
              <p className="eyebrow">CLAIM DETAILS</p>
              <h2>Select a claim</h2>
              <p>
                Choose a claim from the queue to review its story, documents and
                agent activity.
              </p>
            </div>
          )}
          <section className="panel instructions">
            <p className="eyebrow">QUEUE AND CLAIM INSTRUCTIONS · READ ONLY</p>
            <h3>Queue</h3>
            <pre>{instructions.queue}</pre>
            <h3>Claim</h3>
            <pre>{instructions.claim}</pre>
          </section>
        </section>
      </div>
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

function RunPlanView({ run }: Readonly<{ run: Run | null }>) {
  if (!run) return null;
  return (
    <div className="run-plan" aria-label="Current agent run">
      <h3>Agent run</h3>
      {run.summary && <p>{run.summary}</p>}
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
    </div>
  );
}

function ClaimActions({
  selected,
  act,
}: Readonly<{
  selected: Detail;
  act: (operation: string, body?: object) => Promise<void>;
}>) {
  return (
    <div className="actions">
      {selected.status === "waiting" && (
        <button onClick={() => void act("work")}>Start agent review</button>
      )}
      {selected.status === "waiting_for_signoff" && (
        <button
          className="secondary"
          onClick={() => void act("signoff", { handler: "Claims handler" })}
        >
          Sign off
        </button>
      )}
      {selected.decision?.decision === "approve" &&
        selected.paid_amount === null &&
        selected.status === "in_progress" && <span>Payment processing</span>}
      {selected.paid_amount !== null && (
        <span className="paid">
          Paid {money(selected.paid_amount)}
          {selected.paid_by && ` by ${selected.paid_by}`}
          {selected.paid_at &&
            ` · ${new Date(selected.paid_at).toLocaleString()}`}
        </span>
      )}
    </div>
  );
}

function SectionReads({ evidence }: Readonly<{ evidence: string[] }>) {
  if (evidence.length === 0) return null;
  return (
    <div className="evidence-read">
      <h3>Sections read</h3>
      <ul>
        {evidence.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

function PolicyContext({ selected }: Readonly<{ selected: Detail }>) {
  return (
    <>
      <h3>Policy and trip</h3>
      <ul>
        <li>
          Customer: {selected.customer.name}
          <span>{selected.policy.travelers.join(", ")}</span>
        </li>
        <li>
          Trip: {selected.policy.trip.destination}
          <span>
            {selected.policy.trip.departs_on} to{" "}
            {selected.policy.trip.returns_on}
          </span>
        </li>
        <li>
          Plan: {selected.policy.plan}
          <span>Purchased {selected.policy.purchased_on}</span>
        </li>
        <li>
          Trip cost
          <span>{money(selected.policy.trip.trip_cost)}</span>
        </li>
        <li>
          Add-ons
          <span>{selected.policy.add_ons.join(", ") || "None"}</span>
        </li>
      </ul>
      <h3>Customer claim history</h3>
      {selected.customer.previous_claims.length ? (
        <ul>
          {selected.customer.previous_claims.map((previous) => (
            <li key={previous.claim_id}>
              {previous.claim_id} · {previous.summary}
              <span>
                {previous.outcome} · {money(previous.amount_paid)} ·{" "}
                {previous.filed_on}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p>No previous claims.</p>
      )}
    </>
  );
}
