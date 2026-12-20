"""Exercise the same-origin viewer boundary without opening any network socket."""

from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from agentic_trading_lab.investor_relay import create_viewer_relay


class ViewerRelayTests(TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(create_viewer_relay(), base_url="http://127.0.0.1"))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.token = self.enterContext(patch("pathlib.Path.read_text", return_value="fictional-viewer"))
        self.get = self.enterContext(patch("agentic_trading_lab.investor_relay.httpx.get"))
        self.book = {"experiment_id": "trial", "book_id": "standard"}
        self.selection = {**self.book, "run_id": "sample", "as_of": "2026-12-17T09:00:00+05:30"}

    def test_fixed_gets_only_and_no_browser_credentials(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, "/api/investor/summary").status_code, 405)
        for action in ("advance", "tracking-retry", "status", "start", "control", "replay", "review", "drift-review", "policy"):
            self.assertEqual(self.client.get(f"/api/investor/{action}").status_code, 404)
            self.assertEqual(self.client.post(f"/api/investor/{action}").status_code, 404)
        for headers in ({"Authorization": "Bearer operator"}, {"Origin": "https://other.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.client.get("/api/investor/runs", params=self.book, headers=headers).status_code, 403)
        for changes in ({"url": "http://other.invalid"}, {"export": "true"}, {"book_id": ["one", "two"]}):
            self.assertEqual(self.client.get("/api/investor/runs", params={**self.book, **changes}).status_code, 422)
        self.get.assert_not_called()
        self.token.assert_not_called()

    def test_projects_only_the_matching_book_and_rejects_redirects_and_error_details(self):
        def read():
            return self.client.get("/api/investor/runs", params=self.book, headers={"Cookie": "ignored"})

        headers = {"x-market-flow": "fixture"}
        body = {**self.book, "data_class": "fictional", "runs": []}
        self.get.return_value = httpx.Response(200, headers=headers, json=body)
        response = read()
        self.assertEqual(response.json(), body)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.get.assert_called_once_with(
            "http://node-red:1880/market/v2/investor/runs", params=self.book,
            headers={"Authorization": "Bearer fictional-viewer"}, trust_env=False,
            follow_redirects=False, timeout=15,
        )
        for code, payload, receipt, expected in (
            (200, {**body, "book_id": "other"}, headers, 502),
            (200, body, {}, 502),
            (302, {}, headers, 502),
            (403, {"detail": "/private/credential"}, headers, 403),
        ):
            self.get.return_value = httpx.Response(code, headers=receipt, json=payload)
            response = read()
            self.assertEqual(response.status_code, expected)
            self.assertNotIn("/private", response.text)
            self.assertNotIn("fictional-viewer", response.text)

    def test_dashboard_summary_checks_run_and_as_of_and_filters_nested_fields(self):
        body = {
            **self.selection, "cutoff": self.selection["as_of"], "recorded_at": self.selection["as_of"],
            "data_class": "fictional", "currency": "INR", "market": "BOTH", "research": "complete",
            "coverage": {"listings": 8}, "tracking": [], "history": [],
            "readiness": [], "benchmark": None, "previous_session": "2026-12-16",
            "model_calls": 0, "latency_ms": None, "tokens": None,
            "families": {"company": "partial", "market": "partial", "participants": "missing", "macro": "partial"},
            "findings": [{"role": "company_ownership", "subject": "B", "attempt": 1, "status": "complete",
                          "citation_count": 2, "raw": "private report"}],
        }
        for changes, expected in (({}, 200), ({"run_id": "other"}, 502),
                                  ({"as_of": "2026-12-18T09:00:00+05:30"}, 502),
                                  ({"data_class": "historical"}, 502),
                                  ({"tracking": [{"step": 3, "status": "pending"}]}, 502)):
            self.get.return_value = httpx.Response(200, json={**body, **changes}, headers={"x-market-flow": "fixture"})
            response = self.client.get("/api/investor/summary", params=self.selection)
            self.assertEqual(response.status_code, expected, response.text)
            self.assertNotIn("private report", response.text)
            self.assertEqual(self.get.call_args.args[0], "http://node-red:1880/market/v2/investor/summary")
            self.assertEqual(self.get.call_args.kwargs["params"], self.selection)
