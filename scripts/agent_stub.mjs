import { createServer } from "node:http";

const backend = "http://127.0.0.1:8000";

const server = createServer(async (request, response) => {
  if (request.url === "/health") {
    response.writeHead(200).end("ok");
    return;
  }
  if (request.method === "POST" && request.url?.endsWith("/resume")) {
    const claimId = request.url.split("/")[2];
    const claimResponse = await fetch(`${backend}/api/claims/${claimId}`);
    const claim = await claimResponse.json();
    const payment = await fetch(`${backend}/api/claims/${claimId}/pay`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount: claim.decision.payout }),
    });
    response.writeHead(payment.ok ? 200 : 409, {
      "Content-Type": "application/json",
    });
    response.end(JSON.stringify({ resumed: payment.ok }));
    return;
  }
  response.writeHead(200, { "Content-Type": "application/json" });
  response.end(JSON.stringify({ accepted: true }));
});

server.listen(8003, "127.0.0.1");
