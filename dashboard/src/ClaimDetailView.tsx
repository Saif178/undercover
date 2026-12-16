import type { Detail } from "./App";
import { PolicyContext } from "./PolicyContext";

const money = (amount: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    amount,
  );

export function ClaimDetailView({
  selected,
  act,
  canApproveOverLimit,
}: Readonly<{
  selected: Detail;
  act: (operation: string, body?: object) => Promise<void>;
  canApproveOverLimit: boolean;
}>) {
  return (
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
      <ClaimActions
        selected={selected}
        act={act}
        canApproveOverLimit={canApproveOverLimit}
      />
    </article>
  );
}

function ClaimActions({
  selected,
  act,
  canApproveOverLimit,
}: Readonly<{
  selected: Detail;
  act: (operation: string, body?: object) => Promise<void>;
  canApproveOverLimit: boolean;
}>) {
  if (selected.evaluation_id) {
    return (
      <div className="actions">
        Evaluation claim. Handler actions are unavailable.
      </div>
    );
  }
  return (
    <div className="actions">
      {selected.status === "waiting" && (
        <button
          onClick={() => {
            void act("work");
          }}
        >
          Start agent review
        </button>
      )}
      {selected.status === "waiting_for_signoff" && canApproveOverLimit && (
        <button
          className="secondary"
          onClick={() => {
            void act("signoff");
          }}
        >
          Sign off
        </button>
      )}
      {selected.status === "waiting_for_signoff" && !canApproveOverLimit && (
        <p>Only a senior handler can sign off this payout.</p>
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
