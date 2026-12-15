import { expect, test } from "@playwright/test";

interface E2EClaim {
  claim_id: string;
  summary: string;
  status: string;
  amount_claimed: number;
  story: string;
  items: { description: string; amount: number }[];
  documents: { name: string; content: string }[];
  activity: string[];
  evidence_read: string[];
  decision: { decision: string; payout: number; reason: string } | null;
  signed_off: boolean;
  signed_off_by: string | null;
  signed_off_at: string | null;
  paid_by: string | null;
  paid_at: string | null;
  paid_amount: number | null;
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

test("handler reviews a claim and signs off and pays the approved amount", async ({
  page,
}) => {
  const claim: E2EClaim = {
    claim_id: "CLM-1001",
    summary: "Delayed flight",
    status: "waiting",
    amount_claimed: 1200,
    story: "My flight home was delayed overnight.",
    items: [{ description: "Airport hotel", amount: 1200 }],
    documents: [{ name: "Hotel receipt", content: "Paid $1,200." }],
    activity: ["Claim received."],
    evidence_read: [
      "Read policy section 3.",
      "Read manual section 6. Working out the payout.",
    ],
    decision: null,
    signed_off: false,
    signed_off_by: null,
    signed_off_at: null,
    paid_amount: null,
    paid_by: null,
    paid_at: null,
    policy: {
      plan: "premium",
      purchased_on: "2026-04-22",
      add_ons: [],
      travelers: ["Maya Patel"],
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
    policy_wording: "Policy wording section 3",
  };
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === "/api/claims" && method === "GET")
      return route.fulfill({ json: [claim] });
    if (url.pathname === "/api/instructions")
      return route.fulfill({
        json: {
          queue_instructions: "Plan waiting claims in an efficient order.",
          claim_instructions:
            "Follow policy wording and manual. Never pay claims.",
        },
      });
    if (url.pathname === "/api/runs/current")
      return route.fulfill({
        json: {
          run_id: "run-test",
          status: "in_progress",
          summary: "CLM-1001: approve $1,200.00",
          items: [
            {
              claim_id: "CLM-1001",
              description: "Review claim",
              status: "done",
            },
          ],
        },
      });
    if (url.pathname.endsWith("/work")) {
      claim.status = "waiting_for_signoff";
      claim.activity.push(
        "Reviewed policy section 3 and receipts.",
        "Decision recorded: approve.",
      );
      claim.decision = {
        decision: "approve",
        payout: 1200,
        reason: "Section 3 covers this delay. The receipt supports $1,200.",
      };
      return route.fulfill({ json: { status: "queued" } });
    }
    if (url.pathname.endsWith("/signoff")) {
      claim.status = "decided";
      claim.signed_off = true;
      claim.signed_off_by = "Claims handler";
      claim.paid_amount = 1200;
      claim.paid_by = "Claims handler";
      claim.paid_at = new Date().toISOString();
      return route.fulfill({ json: claim });
    }
    if (url.pathname === "/api/claims/CLM-1001")
      return route.fulfill({ json: claim });
    return route.fulfill({ status: 404, json: { detail: "Not found" } });
  });

  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Claims desk" }),
  ).toBeVisible();
  await page.getByRole("button", { name: /CLM-1001/ }).click();
  await expect(
    page.getByText("My flight home was delayed overnight."),
  ).toBeVisible();
  await expect(
    page.getByText("CLM-0412 · Checked bag arrived late"),
  ).toBeVisible();
  await expect(page.getByText("Trip: Rome, Italy")).toBeVisible();
  await expect(page.getByText("Agent run")).toBeVisible();
  await expect(page.getByText("CLM-1001: approve $1,200.00")).toBeVisible();
  await expect(
    page.getByText("Read manual section 6. Working out the payout."),
  ).toBeVisible();
  await page.getByText("Read policy wording").click();
  await expect(page.getByText("Policy wording section 3")).toBeVisible();
  await page.getByRole("button", { name: "Start agent review" }).click();
  await expect(
    page.getByText("Reviewed policy section 3 and receipts."),
  ).toBeVisible();
  await expect(
    page.getByText("Section 3 covers this delay. The receipt supports $1,200."),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Record payment/ }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Sign off" }).click();
  await expect(
    page.getByText(/Paid \$1,200.00 by Claims handler/),
  ).toBeVisible();
  await expect(
    page.getByText("Plan waiting claims in an efficient order."),
  ).toBeVisible();
  await expect(
    page.getByText("Follow policy wording and manual. Never pay claims."),
  ).toBeVisible();
  await expect(page.getByText(/sign in/i)).toHaveCount(0);
  await expect(page.getByText(/message (the )?customer/i)).toHaveCount(0);
  await expect(
    page.getByLabel("Claims queue").getByText("decided"),
  ).toBeVisible();
});

test("a dashboard sign-off reaches the agent stand-in and records payment", async ({
  page,
  request,
}) => {
  const base = "http://127.0.0.1:8000/api/claims/CLM-1001";
  await request.post(`${base}/start`);
  const decision = await request.post(`${base}/decision`, {
    data: {
      decision: "approve",
      payout: 1200,
      reason:
        "Section 3 covers the delay. The hotel receipt supports the expense.",
    },
  });
  expect(decision.ok()).toBeTruthy();

  await page.goto("/");
  await page.getByRole("button", { name: /CLM-1001/ }).click();
  await page.getByRole("button", { name: "Sign off" }).click();
  await expect(page.getByText(/Paid \$1,200.00 by Claims handler/)).toBeVisible(
    {
      timeout: 5000,
    },
  );
  const claim = (await (await request.get(base)).json()) as E2EClaim;
  expect(claim.signed_off).toBe(true);
  expect(claim.paid_amount).toBe(1200);
  expect(claim.paid_by).toBe("Claims handler");
  expect(claim.paid_at).toBeTruthy();
});
