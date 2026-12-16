"""Backend client used only by the improvement agent and its tools."""

import httpx

BACKEND_URL = "http://localhost:8000"


class ImproverBackend:
    """Expose improvement-only backend operations to the improver tools."""

    def __init__(self, round_id: str) -> None:
        self.round_id = round_id

    def get_round(self) -> dict:
        """Read the persisted state for this round."""
        return self._request("GET", f"/api/improvements/{self.round_id}")

    def current_recipe(self) -> dict:
        """Read the recipe currently assigned to new improvement rounds."""
        return self._request("GET", "/api/recipes/current")

    def estimate_evaluations(
        self, dataset: str, configuration_version: int, count: int = 1
    ) -> dict:
        """Estimate spend for one or more round evaluations."""
        return self._request(
            "POST",
            f"/api/improvements/{self.round_id}/estimate",
            {
                "dataset": dataset,
                "configuration_version": configuration_version,
                "count": count,
            },
        )

    def read_results(self) -> dict:
        """Read the current evaluation context and round budget."""
        return self._request("POST", f"/api/improvements/{self.round_id}/context")

    def save_state(self, update: dict) -> dict:
        """Persist service progress and proposal metadata."""
        return self._request("POST", f"/api/improvements/{self.round_id}/state", update)

    def propose_configuration(self, proposal: dict) -> dict:
        """Create an immutable candidate version after approval."""
        return self._request(
            "POST", f"/api/improvements/{self.round_id}/configuration", proposal
        )

    def propose_recipe(self, proposal: dict) -> dict:
        """Create a recipe version after approval."""
        return self._request(
            "POST", f"/api/improvements/{self.round_id}/recipe", proposal
        )

    def start_evaluation(self, dataset: str, configuration_version: int) -> dict:
        """Start one round evaluation against its frozen candidate version."""
        return self._request(
            "POST",
            f"/api/improvements/{self.round_id}/evaluations",
            {
                "dataset": dataset,
                "size": "whole",
                "concurrency": self.get_round()["settings"]["evaluation_concurrency"],
                "configuration_version": configuration_version,
            },
        )

    def get_evaluation(self, evaluation_id: str) -> dict:
        """Read a completed evaluation's result measures."""
        return self._request("GET", f"/api/evaluations/{evaluation_id}")

    def save_verdict(self, verdict: dict) -> dict:
        """Persist one candidate verdict and promote a kept configuration."""
        return self._request(
            "POST", f"/api/improvements/{self.round_id}/verdict", verdict
        )

    def record_model_usage(self, usage: dict) -> dict:
        """Record improver token use against the improvement round."""
        return self._request("POST", "/api/model-usage", usage)

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        with httpx.Client(base_url=BACKEND_URL, timeout=60) as client:
            response = client.request(method, path, json=payload)
            response.raise_for_status()
            return response.json()
