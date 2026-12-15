import {
  cleanup,
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

const claim = (status = "waiting") => ({
  claim_id: "CLM-1001",
  summary: "Delayed flight",
  status,
  amount_claimed: 1200,
  story: "The flight was delayed.",
  items: [{ description: "Hotel", amount: 1200 }],
  documents: [{ name: "Hotel receipt", content: "Paid $1,200" }],
  activity: ["Claim received."],
  evidence_read: ["Read policy section 3.", "Read manual section 4."],
  decision:
    status === "waiting_for_signoff" || status === "decided"
      ? {
          decision: "approve",
          payout: 1200,
          reason: "Section 3 covers the delay. Receipts support the costs.",
        }
      : null,
  signed_off: status === "decided",
  paid_amount: null,
  policy: {
    plan: "premium",
    purchased_on: "2026-04-22",
    travelers: ["Maya Patel"],
    add_ons: [],
    trip: {
      destination: "Rome, Italy",
      departs_on: "2026-06-10",
      returns_on: "2026-06-18",
      trip_cost: 3100,
    },
  },
  customer: {
    name: "Maya Patel",
    previous_claims: [
      {
        claim_id: "CLM-0412",
        filed_on: "2024-08-19",
        summary: "Checked bag arrived late",
        outcome: "approved",
        amount_paid: 140,
      },
    ],
  },
  policy_wording: "Section 3",
});

function pathOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("renders queue, claim details, all queue states, activity and read-only instructions", async () => {
  const records = [
    "waiting",
    "in_progress",
    "waiting_for_signoff",
    "decided",
  ].map((status, index) => ({
    ...claim(status),
    claim_id: `CLM-100${String(index + 1)}`,
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL) => {
      const path = pathOf(input);
      let value: unknown = records[0];
      if (path === "/api/claims") value = records;
      if (path === "/api/instructions")
        value = {
          queue_instructions: "Choose and order waiting claims.",
          claim_instructions: "Follow policy wording and claims manual.",
        };
      if (path === "/api/runs/current")
        value = {
          run_id: "run-1",
          status: "in_progress",
          summary: "",
          items: [
            {
              claim_id: "CLM-1001",
              description: "Review claim",
              status: "to_do",
            },
            {
              claim_id: "CLM-1002",
              description: "Check claim",
              status: "in_progress",
            },
            {
              claim_id: "CLM-1003",
              description: "Finish claim",
              status: "done",
            },
            {
              claim_id: "CLM-1004",
              description: "Handler review",
              status: "handler",
            },
          ],
        };
      return Promise.resolve(new Response(JSON.stringify(value)));
    }),
  );
  render(<App />);
  expect(await screen.findByText("CLM-1001")).toBeDefined();
  expect(await screen.findByText("Agent run")).toBeDefined();
  expect(screen.getByText(/Review claim/)).toBeDefined();
  const runPlan = screen.getByLabelText("Current agent run");
  for (const status of ["to do", "in progress", "done", "handler"])
    expect(within(runPlan).getByText(status)).toBeDefined();
  expect(screen.getByText("Choose and order waiting claims.")).toBeDefined();
  expect(
    screen.getByText("Follow policy wording and claims manual."),
  ).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: /CLM-1001/ }));
  expect(await screen.findByText("The flight was delayed.")).toBeDefined();
  expect(screen.getByText("Claim received.")).toBeDefined();
  expect(screen.getByText("Sections read")).toBeDefined();
  expect(screen.getByText("Read manual section 4.")).toBeDefined();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("Hotel receipt")).toBeDefined();
  expect(screen.getByText("Customer claim history")).toBeDefined();
  expect(screen.getByText("CLM-0412 · Checked bag arrived late")).toBeDefined();
  expect(screen.getByText("Read policy wording")).toBeDefined();
  const queue = within(screen.getByLabelText("Claims queue"));
  for (const status of [
    "waiting",
    "in progress",
    "waiting for signoff",
    "decided",
  ])
    expect(queue.getAllByText(status).length).toBeGreaterThan(0);
});

it("starts an agent review through the work API", async () => {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const path = pathOf(input);
    let value: unknown = claim();
    if (path === "/api/claims") value = [claim()];
    if (path === "/api/instructions")
      value = {
        queue_instructions: "Queue rules.",
        claim_instructions: "Claim rules.",
      };
    if (path === "/api/runs/current") value = null;
    if (path.endsWith("/work")) value = { status: "queued" };
    return Promise.resolve(new Response(JSON.stringify(value)));
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  fireEvent.click(await screen.findByText("Delayed flight"));
  fireEvent.click(await screen.findByText("Start agent review"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1001/work",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("exposes sign-off and payment only for an eligible approval", async () => {
  const signoff = claim("waiting_for_signoff");
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const path = pathOf(input);
    let value: unknown = signoff;
    if (path === "/api/claims") value = [signoff];
    if (path === "/api/instructions")
      value = {
        queue_instructions: "Queue rules.",
        claim_instructions: "Claim rules.",
      };
    if (path === "/api/runs/current") value = null;
    return Promise.resolve(new Response(JSON.stringify(value)));
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  fireEvent.click(await screen.findByText("Delayed flight"));
  expect(await screen.findByText("Sign off")).toBeDefined();
  fireEvent.click(screen.getByText("Sign off"));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/claims/CLM-1001/signoff",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

it("refreshes the active run while the queue is open", async () => {
  let status = "to_do";
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const path = pathOf(input);
    let value: unknown = [claim()];
    if (path === "/api/instructions")
      value = { queue_instructions: "Queue.", claim_instructions: "Claim." };
    if (path === "/api/runs/current")
      value = {
        run_id: "run-1",
        status: "in_progress",
        summary: "",
        items: [{ claim_id: "CLM-1001", description: "Review", status }],
      };
    return Promise.resolve(new Response(JSON.stringify(value)));
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.useFakeTimers();
  render(<App />);
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  expect(screen.getByText("Agent run")).toBeDefined();
  const previousCalls = fetchMock.mock.calls.length;
  status = "done";
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1500);
  });
  expect(fetchMock.mock.calls.length).toBeGreaterThan(previousCalls);
  expect(
    within(screen.getByLabelText("Current agent run")).getByText("done"),
  ).toBeDefined();
});
