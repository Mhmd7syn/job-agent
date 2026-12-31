import subprocess
import sys
import time
import os
import unittest

import pytest
from fastapi.testclient import TestClient


HEAVY_MODULES = (
    'playwright', 'selenium', 'bs4', 'curl_cffi',
    'docx', 'pdfplumber', 'pypdf',
    'google.genai'
)

# Project root directory (parent of tests/)
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestStartupLatency(unittest.TestCase):
    @pytest.mark.run(order=1)
    def test_web_app_cold_import_skips_heavy_modules(self):
        """Verify heavy scraper/LLM/document modules are not eagerly imported by web.app."""
        heavy_check = ','.join(f"'{m}'" for m in HEAVY_MODULES)
        code = (
            "import sys, time; "
            "t0 = time.perf_counter(); "
            "import web.app; "
            "elapsed = time.perf_counter() - t0; "
            f"heavy = [m for m in ({heavy_check}) if m in sys.modules]; "
            "print(f'ELAPSED={elapsed:.3f}'); "
            "print('HEAVY=' + ','.join(heavy))"
        )
        # Unset GEMINI_API_KEY to ensure cold import doesn't load google.genai lazily
        env = os.environ.copy()
        env.pop("GEMINI_API_KEY", None)
        res = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            cwd=PROJECT_ROOT,
            env=env,
        )
        elapsed = None
        heavy = []
        for line in res.stdout.splitlines():
            if line.startswith("ELAPSED="):
                elapsed = float(line.split("=", 1)[1])
            elif line.startswith("HEAVY="):
                val = line.split("=", 1)[1].strip()
                heavy = [h for h in val.split(",") if h]

        self.assertIsNotNone(elapsed)
        self.assertEqual(heavy, [], f"Heavy modules eagerly imported: {heavy}")
        self.assertLess(elapsed, 2.0, f"Cold import took too long: {elapsed:.3f}s")

    def test_root_endpoint_responds_fast(self):
        """Verify GET / responds with 200 OK quickly without blocking."""
        from web.app import app

        client = TestClient(app)
        t0 = time.perf_counter()
        response = client.get("/")
        elapsed = time.perf_counter() - t0

        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 1.0, f"GET / took {elapsed:.3f}s")

    def test_pending_updates_endpoint_no_regression(self):
        """Verify /api/pending-updates works without eager imports."""
        from web.app import app
        client = TestClient(app)
        response = client.get("/api/pending-updates")
        self.assertEqual(response.status_code, 200)
        self.assertIn("proposals", response.json())

    def test_resolve_pending_update_accept(self):
        """Verify /api/pending-updates/action accept works."""
        from web.app import app
        import os
        from core.config_tuner import _get_alert_path

        alert_path = _get_alert_path()
        os.makedirs(os.path.dirname(alert_path), exist_ok=True)
        test_proposals = [{"id": "test_1", "field": "SKILLS", "type": "add", "value": "python", "display_name": "Skills: python", "reason": "test", "source": "test"}]
        import json
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump(test_proposals, f)

        client = TestClient(app)
        response = client.post("/api/pending-updates/action", json={"id": "test_1", "action": "accept"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertTrue(data["accepted"])

        # Verify proposal was removed
        response = client.get("/api/pending-updates")
        self.assertEqual(response.json()["proposals"], [])

        # Cleanup
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump([], f)

    def test_resolve_pending_update_reject(self):
        """Verify /api/pending-updates/action reject works."""
        from web.app import app
        import os
        from core.config_tuner import _get_alert_path

        alert_path = _get_alert_path()
        os.makedirs(os.path.dirname(alert_path), exist_ok=True)
        test_proposals = [{"id": "test_2", "field": "SKILLS", "type": "add", "value": "java", "display_name": "Skills: java", "reason": "test", "source": "test"}]
        import json
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump(test_proposals, f)

        client = TestClient(app)
        response = client.post("/api/pending-updates/action", json={"id": "test_2", "action": "reject"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertFalse(data["accepted"])

        # Verify proposal was removed
        response = client.get("/api/pending-updates")
        self.assertEqual(response.json()["proposals"], [])

        # Cleanup
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump([], f)

    def test_batch_resolve_pending_updates_accept_all(self):
        """Verify /api/pending-updates/batch-action accept_all works."""
        from web.app import app
        import os
        from core.config_tuner import _get_alert_path

        alert_path = _get_alert_path()
        os.makedirs(os.path.dirname(alert_path), exist_ok=True)
        test_proposals = [
            {"id": "test_3a", "field": "SKILLS", "type": "add", "value": "go", "display_name": "Skills: go", "reason": "test", "source": "test"},
            {"id": "test_3b", "field": "SKILLS", "type": "add", "value": "rust", "display_name": "Skills: rust", "reason": "test", "source": "test"}
        ]
        import json
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump(test_proposals, f)

        client = TestClient(app)
        response = client.post("/api/pending-updates/batch-action", json={"action": "accept_all"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["processed_count"], 2)

        # Verify proposals were cleared
        response = client.get("/api/pending-updates")
        self.assertEqual(response.json()["proposals"], [])

        # Cleanup
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump([], f)

    def test_batch_resolve_pending_updates_reject_all(self):
        """Verify /api/pending-updates/batch-action reject_all works."""
        from web.app import app
        import os
        from core.config_tuner import _get_alert_path

        alert_path = _get_alert_path()
        os.makedirs(os.path.dirname(alert_path), exist_ok=True)
        test_proposals = [{"id": "test_4", "field": "SKILLS", "type": "add", "value": "c++", "display_name": "Skills: c++", "reason": "test", "source": "test"}]
        import json
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump(test_proposals, f)

        client = TestClient(app)
        response = client.post("/api/pending-updates/batch-action", json={"action": "reject_all"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["processed_count"], 1)

        # Verify proposals were cleared
        response = client.get("/api/pending-updates")
        self.assertEqual(response.json()["proposals"], [])

        # Cleanup
        with open(alert_path, 'w', encoding='utf-8') as f:
            json.dump([], f)


if __name__ == "__main__":
    unittest.main()
