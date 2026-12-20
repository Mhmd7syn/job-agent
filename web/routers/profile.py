import os
import sys
import shutil
import logging
import subprocess
import asyncio
from typing import Dict, Any, Optional, List
from fastapi import APIRouter, HTTPException, UploadFile, File
from pydantic import BaseModel

from core.applicant_profile import load_profile, save_profile, scan_resume_directory
from core.database import backfill_job_classifications
from core.task_scheduler import sync_autopilot_windows_task

router = APIRouter()
logger = logging.getLogger(__name__)

login_process = None


@router.get("/api/profile")
def get_profile_endpoint():
    return load_profile()

@router.post("/api/profile")
def save_profile_endpoint(profile_data: Dict[str, Any]):
    success = save_profile(profile_data)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save profile data.")
    if "auto_apply_settings" in profile_data:
        sync_autopilot_windows_task(profile_data["auto_apply_settings"])
    return {"status": "success", "profile": load_profile()}

@router.api_route("/api/profile/scan-resumes", methods=["GET", "POST"])
def scan_resumes_endpoint(base_dir: Optional[str] = None):
    return scan_resume_directory(base_dir)

@router.post("/api/upload-role-resume")
async def upload_role_resume_endpoint(file: UploadFile = File(...)):
    """Uploads a role resume PDF/DOCX to data/resumes and returns its saved absolute path."""
    try:
        resumes_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "resumes")
        os.makedirs(resumes_dir, exist_ok=True)
        safe_filename = os.path.basename(file.filename)
        dest_path = os.path.join(resumes_dir, safe_filename)
        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        abs_path = os.path.abspath(dest_path)
        return {
            "status": "success",
            "filename": safe_filename,
            "file_path": abs_path,
            "size_kb": round(os.path.getsize(dest_path) / 1024, 1)
        }
    except Exception as e:
        logger.error(f"Error uploading role resume: {e}")
        return {"status": "error", "error": str(e)}

@router.post("/api/check-resume-file")
async def check_resume_file_endpoint(req: Dict[str, Any]):
    """Checks whether a given resume file path exists on disk and returns its metadata."""
    path = (req.get("path") or "").strip()
    if not path:
        return {"exists": False, "filename": "", "size_kb": 0}

    if not os.path.isabs(path):
        resolved = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), path)
    else:
        resolved = path

    exists = os.path.exists(resolved) and os.path.isfile(resolved)
    size_kb = round(os.path.getsize(resolved) / 1024, 1) if exists else 0
    return {
        "exists": exists,
        "path": os.path.abspath(resolved) if exists else path,
        "filename": os.path.basename(resolved),
        "size_kb": size_kb
    }


@router.post("/api/browse-resume-file")
async def browse_resume_file_endpoint():
    """Opens a native file dialog (Windows) for selecting a resume file and returns the chosen path."""
    def _open_dialog():
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)
            file_path = filedialog.askopenfilename(
                title="Select Resume File",
                filetypes=[("Resume Files", "*.pdf *.docx *.doc"), ("All Files", "*.*")]
            )
            root.destroy()
            return file_path
        except Exception as e:
            logger.error(f"Error opening file dialog: {e}")
            return ""

    try:
        file_path = await asyncio.to_thread(_open_dialog)
        if not file_path:
            return {"status": "cancelled", "path": ""}

        abs_path = os.path.abspath(file_path)
        size_kb = round(os.path.getsize(abs_path) / 1024, 1) if os.path.exists(abs_path) else 0
        return {
            "status": "success",
            "path": abs_path,
            "filename": os.path.basename(abs_path),
            "size_kb": size_kb
        }
    except Exception as e:
        logger.error(f"Error in browse_resume_file_endpoint: {e}")
        return {"status": "error", "error": str(e), "path": ""}


@router.get("/api/auto-apply/settings")
def get_auto_apply_settings_endpoint():
    profile = load_profile()
    return profile.get("auto_apply_settings", {})

@router.post("/api/auto-apply/settings")
def save_auto_apply_settings_endpoint(settings_data: Dict[str, Any]):
    profile = load_profile()
    profile["auto_apply_settings"] = settings_data
    save_profile(profile)
    sync_autopilot_windows_task(settings_data)
    return {"status": "success", "settings": profile.get("auto_apply_settings", {})}

@router.post("/api/jobs/classify-all")
def classify_all_jobs_endpoint():
    count = backfill_job_classifications()
    return {"status": "success", "classified_count": count}


class LaunchLoginRequest(BaseModel):
    sites: Optional[List[str]] = None


@router.post("/api/auth/launch-login")
def launch_login_endpoint(req: Optional[LaunchLoginRequest] = None):
    """
    Launches scripts/login.py to allow the user to authenticate across job search platforms.
    All sessions and cookies are saved to the persistent profile for scraper and applier reuse.
    """
    global login_process
    if login_process and login_process.poll() is None:
        return {"status": "already_running", "message": "Login browser is already open."}

    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    script_path = os.path.join(root_dir, "scripts", "login.py")

    venv_python = os.path.join(root_dir, "venv", "Scripts", "python.exe")
    python_exe = venv_python if os.path.exists(venv_python) else sys.executable

    cmd = [python_exe, script_path]
    if req and req.sites:
        cmd.extend(req.sites)

    creationflags = 0
    if os.name == "nt":
        # Launch with its own console window so the user sees instructions & can press Enter or close window
        creationflags = subprocess.CREATE_NEW_CONSOLE

    try:
        login_process = subprocess.Popen(
            cmd,
            cwd=root_dir,
            creationflags=creationflags,
        )
        return {
            "status": "started",
            "message": "Login browser launched. Log in and close the window or press Enter in the terminal to save.",
            "pid": login_process.pid,
        }
    except Exception as e:
        logger.error(f"Failed to launch login script: {e}")
        return {"status": "error", "error": str(e)}


@router.get("/api/auth/login-status")
def login_status_endpoint():
    """Checks whether the interactive login manager is currently running."""
    global login_process
    is_running = False
    if login_process and login_process.poll() is None:
        is_running = True
    return {
        "is_running": is_running,
        "pid": login_process.pid if is_running else None,
        "exit_code": login_process.poll() if login_process else None,
    }


@router.post("/api/auth/stop-login")
def stop_login_endpoint():
    """Terminates any active login session process."""
    global login_process
    if login_process and login_process.poll() is None:
        try:
            login_process.terminate()
            return {"status": "stopped"}
        except Exception as e:
            return {"status": "error", "error": str(e)}
    return {"status": "not_running"}


@router.get("/api/auth/platforms")
def platform_auth_status_endpoint():
    """Returns the active login and session status for all supported job platforms."""
    from core.auth_status import check_platform_auth_status
    return {"platforms": check_platform_auth_status()}


