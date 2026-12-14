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
  decision: { decision: string; payout: number; reason: string } | null;
  signed_off: boolean;
  paid_amount: number | null;
  policy: { plan: string };
  customer: { name: string };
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
    decision: null,
    signed_off: false,
    paid_amount: null,
    policy: { plan: "premium" },
    customer: { name: "Maya Patel" },
    policy_wording: "Policy wording section 3",
  };
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === "/api/claims" && method === "GET")
      return route.fulfill({ json: [claim] });
    if (url.pathname === "/api/instructions")
      return route.fulfill({
        json: { instructions: "Follow policy wording. Never pay claims." },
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
      return route.fulfill({ json: claim });
    }
    if (url.pathname.endsWith("/pay")) {
      claim.paid_amount = 1200;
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
    page.getByRole("button", { name: /Record payment/ }),
  ).toBeVisible();
  await page.getByRole("button", { name: /Record payment/ }).click();
  await expect(page.getByText("Paid $1,200.00")).toBeVisible();
  await expect(
    page.getByText("Follow policy wording. Never pay claims."),
  ).toBeVisible();
  await expect(page.getByText(/sign in/i)).toHaveCount(0);
  await expect(page.getByText(/message (the )?customer/i)).toHaveCount(0);
  await expect(
    page.getByLabel("Claims queue").getByText("decided"),
  ).toBeVisible();
});
