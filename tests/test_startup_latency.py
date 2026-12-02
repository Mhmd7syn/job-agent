import subprocess
import sys
import time
import unittest

from fastapi.testclient import TestClient


class TestStartupLatency(unittest.TestCase):
    def test_web_app_cold_import_skips_heavy_modules(self):
        """Verify heavy scraper/LLM/document modules are not eagerly imported by web.app."""
        code = (
            "import sys, time; "
            "t0 = time.perf_counter(); "
            "import web.app; "
            "elapsed = time.perf_counter() - t0; "
            "heavy = [m for m in ('playwright', 'selenium', 'bs4', 'curl_cffi', 'docx', 'pdfplumber', 'pypdf') if m in sys.modules]; "
            "print(f'ELAPSED={elapsed:.3f}'); "
            "print('HEAVY=' + ','.join(heavy))"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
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
        self.assertLess(elapsed, 5.0, f"Cold import took too long: {elapsed:.3f}s")

    def test_root_endpoint_responds_fast(self):
        """Verify GET / responds with 200 OK quickly without blocking."""
        from web.app import app

        client = TestClient(app)
        t0 = time.perf_counter()
        response = client.get("/")
        elapsed = time.perf_counter() - t0

        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 1.0, f"GET / took {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main()
