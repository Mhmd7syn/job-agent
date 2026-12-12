import sys
import unittest
from unittest.mock import patch, MagicMock, mock_open
from fastapi.testclient import TestClient

from core.task_scheduler import (
    sync_autopilot_windows_task,
    get_autopilot_windows_task_status,
    get_scraper_windows_task_status,
    sync_scraper_windows_task,
    _build_task_xml,
    _register_task_from_xml,
    TASK_NAME,
    SCRAPER_TASK_NAME,
    VBS_PATH,
    SCRAPER_VBS_PATH,
    BASE_DIR,
)
from web.app import app

client = TestClient(app)


class TestTaskScheduler(unittest.TestCase):

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler.subprocess.run")
    def test_sync_disabled_removes_task(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        res = sync_autopilot_windows_task({"enabled": False, "max_runs_per_day": 5})
        self.assertEqual(res["status"], "success")
        self.assertFalse(res["task_enabled"])

        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[0], "schtasks")
        self.assertEqual(cmd[1], "/delete")
        self.assertEqual(cmd[3], TASK_NAME)

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler._register_task_from_xml")
    def test_sync_enabled_creates_daily_task_with_interval(self, mock_register):
        mock_register.return_value = MagicMock(returncode=0, stdout="", stderr="")

        res = sync_autopilot_windows_task({"enabled": True, "max_runs_per_day": 5})
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["task_enabled"])

        mock_register.assert_called_once()
        args, _ = mock_register.call_args
        task_name, xml_content = args
        self.assertEqual(task_name, TASK_NAME)
        self.assertIn("DisallowStartIfOnBatteries>false", xml_content)
        self.assertIn("StopIfGoingOnBatteries>false", xml_content)
        self.assertIn("StartWhenAvailable>true", xml_content)
        self.assertIn("PT150M", xml_content)  # 600 / (5 - 1) = 150 min
        self.assertIn("PT10H5M", xml_content)
        self.assertIn("InteractiveToken", xml_content)

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler._register_task_from_xml")
    def test_sync_enabled_single_run(self, mock_register):
        mock_register.return_value = MagicMock(returncode=0, stdout="", stderr="")

        res = sync_autopilot_windows_task({"enabled": True, "max_runs_per_day": 1})
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["task_enabled"])

        mock_register.assert_called_once()
        args, _ = mock_register.call_args
        task_name, xml_content = args
        self.assertEqual(task_name, TASK_NAME)
        self.assertIn("DisallowStartIfOnBatteries>false", xml_content)
        self.assertIn("StopIfGoingOnBatteries>false", xml_content)
        self.assertIn("StartWhenAvailable>true", xml_content)
        self.assertNotIn("<Repetition>", xml_content)
        self.assertNotIn("<Interval>", xml_content)
        self.assertNotIn("Duration", xml_content)

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler._register_task_from_xml")
    def test_sync_scraper_windows_task(self, mock_register):
        mock_register.return_value = MagicMock(returncode=0, stdout="", stderr="")

        res = sync_scraper_windows_task("04:00")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["task_enabled"])

        mock_register.assert_called_once()
        args, _ = mock_register.call_args
        task_name, xml_content = args
        self.assertEqual(task_name, SCRAPER_TASK_NAME)
        self.assertIn("DisallowStartIfOnBatteries>false", xml_content)
        self.assertIn("StopIfGoingOnBatteries>false", xml_content)
        self.assertIn("StartWhenAvailable>true", xml_content)
        self.assertIn("InteractiveToken", xml_content)
        self.assertIn(SCRAPER_VBS_PATH, xml_content)
        self.assertNotIn("<Repetition>", xml_content)

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler.subprocess.run")
    def test_get_autopilot_task_status(self, mock_run):
        # Test with Last Result = 0 (success)
        stdout = (
            "HostName: DESKTOP\n"
            "TaskName: Job Agent AutoPilot\n"
            "Status: Ready\n"
            "Scheduled Task State: Ready\n"
            "Last Run Time: 12/12/2026 9:00:00 AM\n"
            "Next Run Time: 12/13/2026 9:00:00 AM\n"
            "Last Result: 0\n"
        )
        mock_run.return_value = MagicMock(returncode=0, stdout=stdout, stderr="")
        status = get_autopilot_windows_task_status()
        self.assertTrue(status["exists"])
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["last_result"], 0)
        self.assertTrue(status["last_run_ok"])
        self.assertIsNone(status["error_hint"])

        # Test with Last Result = -2147020576 (error)
        stdout_err = (
            "HostName: DESKTOP\n"
            "TaskName: Job Agent AutoPilot\n"
            "Status: Ready\n"
            "Scheduled Task State: Ready\n"
            "Last Run Time: 12/12/2026 9:00:00 AM\n"
            "Next Run Time: 12/13/2026 9:00:00 AM\n"
            "Last Result: -2147020576\n"
        )
        mock_run.return_value = MagicMock(returncode=0, stdout=stdout_err, stderr="")
        status = get_autopilot_windows_task_status()
        self.assertTrue(status["exists"])
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["last_result"], -2147020576)
        self.assertFalse(status["last_run_ok"])
        self.assertIsNotNone(status["error_hint"])
        self.assertIn("0x800710E0", status["error_hint"])

    @patch("core.task_scheduler.sys.platform", "win32")
    @patch("core.task_scheduler.subprocess.run")
    def test_get_scraper_task_status(self, mock_run):
        # Test with Last Result = 0 (success)
        stdout = (
            "HostName: DESKTOP\n"
            "TaskName: Weekly Job Agent\n"
            "Status: Ready\n"
            "Scheduled Task State: Ready\n"
            "Last Run Time: 12/12/2026 4:00:00 AM\n"
            "Next Run Time: 12/13/2026 4:00:00 AM\n"
            "Last Result: 0\n"
        )
        mock_run.return_value = MagicMock(returncode=0, stdout=stdout, stderr="")
        status = get_scraper_windows_task_status()
        self.assertTrue(status["exists"])
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["last_result"], 0)
        self.assertTrue(status["last_run_ok"])
        self.assertIsNone(status["error_hint"])
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        self.assertIn(SCRAPER_TASK_NAME, cmd)
        self.assertIn("/v", cmd)
        self.assertIn("/fo", cmd)
        self.assertIn("LIST", cmd)

        # Test with Last Result = -2147020576 (error)
        stdout_err = (
            "HostName: DESKTOP\n"
            "TaskName: Weekly Job Agent\n"
            "Status: Ready\n"
            "Scheduled Task State: Ready\n"
            "Last Run Time: 12/12/2026 4:00:00 AM\n"
            "Next Run Time: 12/13/2026 4:00:00 AM\n"
            "Last Result: -2147020576\n"
        )
        mock_run.return_value = MagicMock(returncode=0, stdout=stdout_err, stderr="")
        status = get_scraper_windows_task_status()
        self.assertTrue(status["exists"])
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["last_result"], -2147020576)
        self.assertFalse(status["last_run_ok"])
        self.assertIsNotNone(status["error_hint"])

    @patch("web.routers.autopilot.save_profile")
    @patch("web.routers.autopilot.sync_autopilot_windows_task")
    def test_toggle_endpoint_invokes_task_sync(self, mock_sync, mock_save):
        mock_sync.return_value = {"status": "success", "task_enabled": True}
        res = client.post("/api/autopilot/toggle-state", json={"enabled": True})
        self.assertEqual(res.status_code, 200)
        mock_sync.assert_called_once()
        self.assertTrue(mock_sync.call_args[0][0]["enabled"])

    @patch("web.routers.profile.save_profile")
    @patch("web.routers.profile.sync_autopilot_windows_task")
    def test_save_settings_endpoint_invokes_task_sync(self, mock_sync, mock_save):
        mock_sync.return_value = {"status": "success", "task_enabled": False}
        res = client.post("/api/auto-apply/settings", json={"enabled": False, "max_runs_per_day": 3})
        self.assertEqual(res.status_code, 200)
        mock_sync.assert_called_once()
        self.assertFalse(mock_sync.call_args[0][0]["enabled"])

    def test_autopilot_defaults_to_false(self):
        from core.applicant_profile import AutoApplySettings, CandidateProfile, get_default_profile, is_autopilot_enabled
        from core.quota_manager import is_autopilot_enabled as is_quota_autopilot_enabled

        settings = AutoApplySettings()
        self.assertFalse(settings.enabled)

        profile = CandidateProfile()
        self.assertFalse(profile.auto_apply_settings.enabled)

        def_profile = get_default_profile()
        self.assertFalse(def_profile["auto_apply_settings"]["enabled"])

        self.assertFalse(is_autopilot_enabled(def_profile))
        with patch("core.applicant_profile.load_profile", return_value=def_profile):
            self.assertFalse(is_quota_autopilot_enabled())

    @patch("web.routers.autopilot.load_profile")
    @patch("web.routers.autopilot.get_autopilot_windows_task_status")
    def test_autopilot_status_endpoint_defaults_paused(self, mock_task_status, mock_load):
        mock_load.return_value = {
            "auto_apply_settings": {
                "enabled": False,
                "batch_size_per_run": 3,
                "max_runs_per_day": 5
            }
        }
        mock_task_status.return_value = {"exists": False, "status": "not_scheduled"}
        res = client.get("/api/autopilot/status")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["is_enabled"])
        self.assertTrue(data["is_paused"])
        mock_task_status.assert_called_once()


if __name__ == "__main__":
    unittest.main()