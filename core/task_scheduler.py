import os
import sys
import subprocess
import tempfile
import logging
import xml.sax.saxutils
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)

TASK_NAME = "Job Agent AutoPilot"
SCRAPER_TASK_NAME = "Weekly Job Agent"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VBS_PATH = os.path.join(BASE_DIR, "scripts", "run_autopilot_silent.vbs")
SCRAPER_VBS_PATH = os.path.join(BASE_DIR, "scripts", "run_silent.vbs")


def _build_task_xml(
    command: str,
    arguments: str,
    working_dir: str,
    start_time: str = "09:00",
    interval_minutes: Optional[int] = None,
    duration_iso: Optional[str] = None,
) -> str:
    """Build a Windows Task Scheduler 1.2 XML string."""
    hh, mm = start_time.split(":")
    start_boundary = f"2026-01-01T{hh}:{mm}:00"

    command = xml.sax.saxutils.escape(command)
    arguments = xml.sax.saxutils.escape(arguments)
    working_dir = xml.sax.saxutils.escape(working_dir)

    repetition = ""
    if interval_minutes is not None and duration_iso is not None:
        repetition = f"""
            <Repetition>
                <Interval>PT{interval_minutes}M</Interval>
                <Duration>{duration_iso}</Duration>
                <StopAtDurationEnd>false</StopAtDurationEnd>
            </Repetition>"""

    xml_content = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author/>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start_boundary}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
{repetition}
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <ExecutionTimeLimit>PT4H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{working_dir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""
    return xml_content


def _register_task_from_xml(task_name: str, xml_content: str) -> subprocess.CompletedProcess:
    """Write XML to temp file and register task via schtasks /create /xml."""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", encoding="utf-16", delete=False) as f:
            f.write(xml_content)
            tmp_path = f.name

        cmd = ["schtasks", "/create", "/tn", task_name, "/xml", tmp_path, "/f"]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def sync_autopilot_windows_task(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Synchronizes Windows Task Scheduler task for AutoPilot according to settings:
    - If auto_apply_settings.enabled is True: creates/updates the task with the configured frequency.
    - If auto_apply_settings.enabled is False: removes the scheduled task.
    """
    if sys.platform != "win32":
        return {"status": "skipped", "message": "Task Scheduler is only supported on Windows."}

    if settings is None:
        from core.applicant_profile import load_profile
        profile = load_profile()
        settings = profile.get("auto_apply_settings", {})

    enabled = bool(settings.get("enabled", False))
    max_runs = int(settings.get("max_runs_per_day", 5))

    if not enabled:
        cmd = ["schtasks", "/delete", "/tn", TASK_NAME, "/f"]
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            logger.debug(f"schtasks delete note: {e}")
        return {
            "status": "success",
            "task_enabled": False,
            "message": f"Task '{TASK_NAME}' removed from Windows Task Scheduler."
        }

    if max_runs > 1:
        interval_min = max(15, int(600 / (max_runs - 1)))
        duration_iso = "PT10H5M"
    else:
        interval_min = None
        duration_iso = None

    xml_content = _build_task_xml(
        command="wscript.exe",
        arguments=f'"{VBS_PATH}"',
        working_dir=BASE_DIR,
        start_time="09:00",
        interval_minutes=interval_min,
        duration_iso=duration_iso,
    )

    res = _register_task_from_xml(TASK_NAME, xml_content)

    if res.returncode == 0:
        return {
            "status": "success",
            "task_enabled": True,
            "max_runs_per_day": max_runs,
            "message": f"Task '{TASK_NAME}' successfully configured in Windows Task Scheduler."
        }
    else:
        err = res.stderr.strip() or res.stdout.strip()
        logger.error(f"Failed to register Windows Task '{TASK_NAME}': {err}")
        return {
            "status": "error",
            "task_enabled": False,
            "message": f"Failed to register task: {err}"
        }


def sync_scraper_windows_task(start_time: str = "04:00") -> Dict[str, Any]:
    """Register the Weekly Job Agent scraper task via XML."""
    if sys.platform != "win32":
        return {"status": "skipped", "message": "Task Scheduler is only supported on Windows."}

    xml_content = _build_task_xml(
        command="wscript.exe",
        arguments=f'"{SCRAPER_VBS_PATH}"',
        working_dir=BASE_DIR,
        start_time=start_time,
        interval_minutes=None,
        duration_iso=None,
    )

    res = _register_task_from_xml(SCRAPER_TASK_NAME, xml_content)

    if res.returncode == 0:
        return {
            "status": "success",
            "task_enabled": True,
            "message": f"Task '{SCRAPER_TASK_NAME}' successfully configured in Windows Task Scheduler."
        }
    else:
        err = res.stderr.strip() or res.stdout.strip()
        logger.error(f"Failed to register Windows Task '{SCRAPER_TASK_NAME}': {err}")
        return {
            "status": "error",
            "task_enabled": False,
            "message": f"Failed to register task: {err}"
        }


def _query_windows_task_status(task_name: str) -> Dict[str, Any]:
    """Shared helper to query task status via schtasks /query /v /fo LIST."""
    if sys.platform != "win32":
        return {"exists": False, "status": "unsupported_platform"}

    cmd = ["schtasks", "/query", "/tn", task_name, "/v", "/fo", "LIST"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        logger.error(f"Failed to query Windows Task '{task_name}': {e}")
        return {"exists": False, "status": "error", "message": f"schtasks failed: {e}"}

    if res.returncode != 0:
        return {"exists": False, "status": "not_scheduled"}

    # Parse Key: Value lines from LIST output
    info = {}
    for line in res.stdout.splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            info[key.strip()] = val.strip()

    scheduled_state = info.get("Scheduled Task State", "")
    status_str = info.get("Status", "")
    last_result_str = info.get("Last Result", "")
    last_run_time = info.get("Last Run Time", "")
    next_run_time = info.get("Next Run Time", "")

    if scheduled_state == "Disabled":
        status = "disabled"
    elif "Ready" in status_str:
        status = "ready"
    elif "Running" in status_str:
        status = "running"
    else:
        status = "scheduled"

    last_result = None
    last_run_ok = None
    error_hint = None
    try:
        last_result = int(last_result_str)
        last_run_ok = (last_result == 0)
        if last_result == -2147020576:
            error_hint = "Task refused by Windows Task Scheduler (0x800710E0 - check battery/power or logon policy)."
    except (ValueError, TypeError):
        pass

    return {
        "exists": True,
        "status": status,
        "last_result": last_result,
        "last_run_ok": last_run_ok,
        "last_run_time": last_run_time,
        "next_run_time": next_run_time,
        "error_hint": error_hint,
    }


def get_autopilot_windows_task_status() -> Dict[str, Any]:
    """Queries Windows Task Scheduler for current state of AutoPilot task."""
    return _query_windows_task_status(TASK_NAME)


def get_scraper_windows_task_status() -> Dict[str, Any]:
    """Queries Windows Task Scheduler for current state of Scraper task."""
    return _query_windows_task_status(SCRAPER_TASK_NAME)