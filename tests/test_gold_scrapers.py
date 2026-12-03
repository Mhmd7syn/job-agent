import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup

from core.apply_classifier import classify_and_extract
from scrapers import common as scraper_common
from scrapers.common import (
    extract_embedded_apply_url,
    extract_json_ld_job,
    filter_linkedin_social_noise,
    html_to_text,
    is_valid_specific_apply_url,
    resolve_canonical_apply_url,
)

GOLD_DIR = Path(__file__).parent / "data" / "gold_standard"
MANIFEST_PATH = GOLD_DIR / "fixtures_manifest.json"


def _forbid_network(*args, **kwargs):
    raise AssertionError(f"Live network request attempted in offline test: args={args}")


class TestGoldScrapers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def setUp(self):
        scraper_common._CANONICAL_URL_CACHE.clear()
        self._net_patches = [
            patch("curl_cffi.requests.get", side_effect=_forbid_network),
            patch("requests.get", side_effect=_forbid_network),
            patch("urllib.request.urlopen", side_effect=_forbid_network),
        ]
        for p in self._net_patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._net_patches):
            p.stop()
        scraper_common._CANONICAL_URL_CACHE.clear()

    def test_html_fixtures_extract_expected_apply_urls_offline(self):
        html_fixtures = self.manifest["html_fixtures"]
        self.assertGreaterEqual(len(html_fixtures), 5)

        for entry in html_fixtures:
            with self.subTest(fixture=entry["id"]):
                html = (GOLD_DIR / entry["file"]).read_text(encoding="utf-8")
                extracted = extract_embedded_apply_url(
                    html_content=html,
                    base_url=entry["source_job_url"],
                )
                self.assertEqual(extracted, entry["expected_apply_url"])
                self.assertTrue(
                    is_valid_specific_apply_url(extracted, job_url=entry["source_job_url"])
                )

    def test_text_jd_fixtures_extract_expected_apply_urls_offline(self):
        apply_entries = [
            entry for entry in self.manifest["job_descriptions"] if "expected_apply_url" in entry
        ]
        self.assertTrue(apply_entries)

        for entry in apply_entries:
            with self.subTest(jd=entry["id"]):
                text = (GOLD_DIR / entry["file"]).read_text(encoding="utf-8")
                extracted = extract_embedded_apply_url(text_content=text)
                self.assertEqual(extracted, entry["expected_apply_url"])
                self.assertTrue(is_valid_specific_apply_url(extracted))

    def test_canonical_query_redirect_unwrapping_on_linkedin_fixture(self):
        li_entry = next(
            e for e in self.manifest["html_fixtures"] if e["id"] == "linkedin_safety_redirect"
        )
        html = (GOLD_DIR / li_entry["file"]).read_text(encoding="utf-8")
        soup = BeautifulSoup(html, "html.parser")
        raw_href = soup.find("a", class_="apply-button")["href"]

        self.assertIn("linkedin.com/safety/go/", raw_href)
        resolved = resolve_canonical_apply_url(raw_href)
        self.assertEqual(resolved, li_entry["expected_apply_url"])

        # Repeated lookup uses cache without touching network
        self.assertEqual(resolve_canonical_apply_url(raw_href), li_entry["expected_apply_url"])

    def test_shortlink_http_and_meta_refresh_expansion_mocked(self):
        redirect_resp = MagicMock(
            status_code=302,
            headers={"Location": "https://boards.greenhouse.io/cairoai/jobs/1001"},
            url="https://boards.greenhouse.io/cairoai/jobs/1001",
        )
        with patch("curl_cffi.requests.get", return_value=redirect_resp) as mock_get:
            resolved = resolve_canonical_apply_url("https://lnkd.in/gold1001")
            self.assertEqual(resolved, "https://boards.greenhouse.io/cairoai/jobs/1001")
            mock_get.assert_called_once()

        scraper_common._CANONICAL_URL_CACHE.clear()
        meta_resp = MagicMock(
            status_code=200,
            text='<html><head><meta http-equiv="refresh" content="0;url=https://jobs.lever.co/menadata/2002"></head></html>',
        )
        with patch("curl_cffi.requests.get", return_value=meta_resp) as mock_get:
            resolved_meta = resolve_canonical_apply_url("https://bit.ly/gold2002")
            self.assertEqual(resolved_meta, "https://jobs.lever.co/menadata/2002")
            mock_get.assert_called_once()

    def test_shortlink_circular_redirect_terminates_safely(self):
        resp_a = MagicMock(status_code=302, headers={"Location": "https://bit.ly/loop-b"})
        resp_b = MagicMock(status_code=302, headers={"Location": "https://bit.ly/loop-a"})
        with patch("curl_cffi.requests.get", side_effect=[resp_a, resp_b]) as mock_get:
            resolved = resolve_canonical_apply_url("https://bit.ly/loop-a", max_hops=4)
            self.assertIn(resolved, {"https://bit.ly/loop-a", "https://bit.ly/loop-b"})
            self.assertLessEqual(mock_get.call_count, 2)

    def test_json_ld_and_linkedin_noise_filtering_on_frozen_html(self):
        wuzzuf_html = (GOLD_DIR / "html_fixtures/wuzzuf_external_ats.html").read_text(encoding="utf-8")
        json_ld = extract_json_ld_job(wuzzuf_html)
        self.assertEqual(json_ld.get("title"), "Computer Vision Engineer")
        self.assertEqual(json_ld.get("company"), "CairoAI")
        self.assertIn("Cairo", json_ld.get("location", ""))

        li_html = (GOLD_DIR / "html_fixtures/linkedin_safety_redirect.html").read_text(encoding="utf-8")
        cleaned = filter_linkedin_social_noise(html_to_text(li_html))
        self.assertNotIn("1,240 followers", cleaned)
        self.assertNotIn("Like Comment Repost Share", cleaned)
        self.assertIn("LangGraph", cleaned)

    def test_extracted_urls_classify_to_expected_apply_channels(self):
        expected_platforms = {
            "wuzzuf_external_ats": ("platform", "greenhouse"),
            "bayt_lever_apply": ("platform", "lever"),
            "linkedin_safety_redirect": ("platform", "workday"),
            "tanqeeb_ashby_apply": ("platform", "ashby"),
            "glassdoor_forms_apply": ("form", "google_forms"),
        }
        for entry in self.manifest["html_fixtures"]:
            with self.subTest(fixture=entry["id"]):
                html = (GOLD_DIR / entry["file"]).read_text(encoding="utf-8")
                extracted = extract_embedded_apply_url(
                    html_content=html,
                    base_url=entry["source_job_url"],
                )
                job = {
                    "title": "Test Role",
                    "company": "Test Co",
                    "site": entry["platform"],
                    "job_url": entry["source_job_url"],
                    "apply_url": extracted,
                    "description": html_to_text(html),
                }
                result = classify_and_extract(job)
                exp_type, exp_platform = expected_platforms[entry["id"]]
                self.assertEqual(result["apply_type"], exp_type)
                self.assertEqual(result["apply_payload"]["portal_url"], entry["expected_apply_url"])
                if exp_type == "platform":
                    self.assertEqual(result["apply_payload"]["platform"], exp_platform)


if __name__ == "__main__":
    unittest.main()
