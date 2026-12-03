import os
import re
import json
import logging
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE_PATH = os.path.join(BASE_DIR, "core", "candidate_profile.json")

class PersonalInfo(BaseModel):
    full_name: str = ""
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    country: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    resume_base_dir: str = ""
    default_resume_path: str = ""

class SmartScreening(BaseModel):
    driving_license: bool = False
    military_status: str = "Exempted / Completed"
    notice_period_days: int = 30
    home_country: str = ""
    home_city: str = ""
    sponsorship_outside_home_only: bool = True
    relocate_outside_home_only: bool = True
    expected_salary_egp: int = 0
    expected_salary_usd: int = 0
    current_salary: str = "Negotiable"
    years_experience_by_role: Dict[str, int] = Field(default_factory=lambda: {
        "Computer Vision & AI": 0,
        "Data Science & Machine Learning": 0,
        "Data Analytics & BI": 0,
        "Teaching & STEM Instructor": 0
    })
    resumes_by_role: Dict[str, str] = Field(default_factory=dict)
    expected_salary_by_role: Dict[str, Dict[str, int]] = Field(default_factory=dict)

class AutoApplySettings(BaseModel):
    enabled: bool = False
    batch_size_per_run: int = 3
    max_runs_per_day: int = 5
    min_relevance_score: int = 70
    channels_enabled: Dict[str, bool] = Field(default_factory=lambda: {
        "email": True,
        "whatsapp": True,
        "easy_apply": True,
        "platform": True
    })
    email_provider: str = "gmail"  # 'gmail' or 'office365'
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_email: str = ""
    smtp_app_password: str = ""
    email_signature_path: str = ""
    email_signature_personal: str = ""
    whatsapp_mode: str = "deep_link"  # 'deep_link' (co-pilot) or 'web_automation' (auto-pilot)
    whatsapp_default_language: str = "auto"  # 'auto', 'arabic', 'english'

class WritingStyleSettings(BaseModel):
    tone: str = "Direct & Professional"  # 'Direct & Professional', 'Technical & Detailed', 'Warm & Conversational', 'Executive & Impact-Driven'
    sample_writing: str = ""

class CandidateProfile(BaseModel):
    personal_info: PersonalInfo = Field(default_factory=PersonalInfo)
    smart_screening: SmartScreening = Field(default_factory=SmartScreening)
    auto_apply_settings: AutoApplySettings = Field(default_factory=AutoApplySettings)
    writing_style: WritingStyleSettings = Field(default_factory=WritingStyleSettings)
    custom_qa_pairs: Dict[str, str] = Field(default_factory=dict)

def get_default_profile() -> Dict[str, Any]:
    return CandidateProfile().model_dump()

def load_profile() -> Dict[str, Any]:
    if not os.path.exists(PROFILE_PATH):
        profile = get_default_profile()
        save_profile(profile)
        return profile
    try:
        with open(PROFILE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Validate through model for schema consistency
            return CandidateProfile(**data).model_dump()
    except Exception as e:
        logging.error(f"Error loading {PROFILE_PATH}: {e}")
        return get_default_profile()

def save_profile(profile_data: Dict[str, Any]) -> bool:
    try:
        validated = CandidateProfile(**profile_data).model_dump()
        os.makedirs(os.path.dirname(PROFILE_PATH), exist_ok=True)
        with open(PROFILE_PATH, "w", encoding="utf-8") as f:
            json.dump(validated, f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        logging.error(f"Error saving {PROFILE_PATH}: {e}")
        return False

def is_autopilot_enabled(profile: Optional[Dict[str, Any]] = None) -> bool:
    """Strictly checks if autopilot is enabled. Always defaults to False."""
    if profile is None:
        profile = load_profile()
    settings = profile.get("auto_apply_settings", {})
    return bool(settings.get("enabled", False))

def scan_resume_directory(base_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Scans an optional resume directory where subfolders match role titles.
    If no base directory is provided or configured, returns an empty result.
    """
    target_dir = base_dir or load_profile().get("personal_info", {}).get("resume_base_dir", "")
    
    result = {
        "base_dir": target_dir,
        "exists": bool(target_dir and os.path.exists(target_dir)),
        "roles_found": {},
        "ignored_items": []
    }
    
    if not result["exists"]:
        return result
        
    ignored_names = {"shared", "build.bat", "build.ps1", ".git", ".vscode", "ats-review.pdf"}
    
    try:
        for entry in os.scandir(target_dir):
            if entry.name.lower() in ignored_names:
                result["ignored_items"].append(entry.name)
                continue
                
            if entry.is_dir():
                role_name = entry.name
                pdf_files = []
                cover_letters = []
                
                for f in os.scandir(entry.path):
                    if f.is_file() and f.name.lower().endswith(".pdf"):
                        if "ats" in f.name.lower() or "review" in f.name.lower():
                            result["ignored_items"].append(f"{role_name}/{f.name}")
                            continue
                        if "cover" in f.name.lower():
                            cover_letters.append({
                                "filename": f.name,
                                "path": f.path,
                                "size_kb": round(f.stat().st_size / 1024, 1)
                            })
                        else:
                            pdf_files.append({
                                "filename": f.name,
                                "path": f.path,
                                "size_kb": round(f.stat().st_size / 1024, 1)
                            })
                            
                primary_cv = pdf_files[0] if pdf_files else None
                result["roles_found"][role_name] = {
                    "folder_path": entry.path,
                    "primary_cv": primary_cv,
                    "cover_letter": cover_letters[0] if cover_letters else None,
                    "all_pdfs": pdf_files
                }
    except Exception as e:
        logging.error(f"Error scanning resume directory {target_dir}: {e}")
        result["error"] = str(e)
        
    return result

def get_resume_for_role(role_title: str) -> Optional[str]:
    """
    Returns the absolute path to the resume matching the target role or job title.
    Uses the explicit resume settings configured per role in the user settings,
    without hardcoded role paths or keyword mappings.
    """
    import core.config as app_config

    roles = getattr(app_config, "ROLES", [])
    if not roles:
        try:
            config_path = os.path.join(os.path.dirname(__file__), "config.json")
            if os.path.exists(config_path):
                with open(config_path, "r", encoding="utf-8") as f:
                    cdata = json.load(f)
                    roles = cdata.get("ROLES", [])
        except Exception as e:
            logging.error(f"Error loading roles from config: {e}")
            roles = []

    profile = load_profile()
    profile_resumes = profile.get("smart_screening", {}).get("resumes_by_role", {})
    default_resume = profile.get("personal_info", {}).get("default_resume_path", "").strip()

    def _resolve_valid_path(p: Optional[str]) -> Optional[str]:
        if not p or not str(p).strip():
            return None
        clean_p = str(p).strip()
        if os.path.isabs(clean_p):
            return clean_p
        resolved = os.path.join(BASE_DIR, clean_p)
        return os.path.abspath(resolved)

    if not roles and not profile_resumes:
        return _resolve_valid_path(default_resume)

    rt_lower = (role_title or "").strip().lower()

    # 1. Exact match against configured role title
    for r in roles:
        title = r.get("title", "").strip()
        if title and title.lower() == rt_lower:
            cv = r.get("resume_path") or profile_resumes.get(title)
            if cv:
                return _resolve_valid_path(cv)

    for prof_title, cv in profile_resumes.items():
        if prof_title.strip().lower() == rt_lower and cv:
            return _resolve_valid_path(cv)

    # 2. Case-insensitive substring match on role title
    for r in roles:
        title = r.get("title", "").strip()
        if title:
            t_lower = title.lower()
            if t_lower in rt_lower or rt_lower in t_lower:
                cv = r.get("resume_path") or profile_resumes.get(title)
                if cv:
                    return _resolve_valid_path(cv)

    for prof_title, cv in profile_resumes.items():
        pt_lower = prof_title.strip().lower()
        if pt_lower and (pt_lower in rt_lower or rt_lower in pt_lower) and cv:
            return _resolve_valid_path(cv)

    # 3. Match against configured search terms and title keywords from settings
    best_role = None
    best_score = 0
    rt_tokens = set(re.split(r'[\s&/,\-\+_]+', rt_lower))

    for r in roles:
        title = r.get("title", "").strip()
        cv = r.get("resume_path") or profile_resumes.get(title)
        if not cv:
            continue
        terms = r.get("english_terms", r.get("terms", []))
        score = 0

        # Exact phrase match in search terms (highest priority)
        for term in terms:
            term_clean = term.strip().lower()
            if not term_clean:
                continue
            if term_clean in rt_lower:
                score += len(term_clean) * 5
            elif rt_lower in term_clean and len(rt_lower) >= 4:
                score += len(rt_lower) * 3

        # Title words match (e.g., 'instructor', 'analyst', 'vision')
        title_tokens = [w for w in re.split(r'[\s&/,\-\+_]+', title.lower()) if len(w) >= 3 and w not in {'and', 'the', 'for'}]
        for tw in title_tokens:
            if tw in rt_tokens or (len(tw) >= 4 and tw in rt_lower):
                score += len(tw) * 3

        # Term tokens match
        for term in terms:
            for tw in re.split(r'[\s&/,\-\+_]+', term.lower()):
                if len(tw) >= 4 and tw not in {'and', 'the', 'for', 'with'} and (tw in rt_tokens or tw in rt_lower):
                    score += len(tw)

        if score > best_score:
            best_score = score
            best_role = r

    if best_role and best_score > 0:
        cv = best_role.get("resume_path") or profile_resumes.get(best_role.get("title"))
        if cv:
            return _resolve_valid_path(cv)

    # 4. Fallback: default_resume if specified, else the first configured role with a resume
    if default_resume:
        return _resolve_valid_path(default_resume)

    for r in roles:
        cv = r.get("resume_path") or profile_resumes.get(r.get("title"))
        if cv:
            return _resolve_valid_path(cv)

    for cv in profile_resumes.values():
        if cv:
            return _resolve_valid_path(cv)

    return None

def resolve_contextual_screening(job_location: str, job_country: str = "") -> Dict[str, Any]:
    """
    Resolves visa sponsorship, relocation, and driving license rules based on candidate preferences.
    """
    profile = load_profile()
    screening = profile.get("smart_screening", {})
    home_country = (screening.get("home_country") or "").strip().lower()
    home_city = (screening.get("home_city") or "").strip().lower()
    
    loc_str = f"{job_location} {job_country}".lower()
    
    is_in_home_city = bool(home_city and (home_city in loc_str))
    is_in_home_country = bool((home_country and (home_country in loc_str)) or is_in_home_city)
    
    # Context-aware Sponsorship:
    # If in home country -> No sponsorship needed (False)
    # If outside home country -> Sponsorship needed (True)
    if screening.get("sponsorship_outside_home_only", True):
        requires_sponsorship = not is_in_home_country
    else:
        requires_sponsorship = False
        
    # Context-aware Relocation:
    # If in home city -> Relocation not needed (False)
    # If outside home city / country -> Relocation willing (True)
    if screening.get("relocate_outside_home_only", True):
        willing_to_relocate = not is_in_home_city
    else:
        willing_to_relocate = True
        
    return {
        "driving_license": screening.get("driving_license", False),
        "military_status": screening.get("military_status", "Exempted / Completed"),
        "notice_period_days": screening.get("notice_period_days", 30),
        "requires_visa_sponsorship": requires_sponsorship,
        "willing_to_relocate": willing_to_relocate,
        "is_home_country": is_in_home_country,
        "is_home_city": is_in_home_city
    }

def resolve_expected_salary_for_role(
    role_title: Optional[str],
    currency: str = "egp",
    profile: Optional[Dict[str, Any]] = None,
    config: Optional[dict] = None
) -> int:
    """
    Resolves the expected salary for a given role title and currency ('egp' or 'usd').
    Prioritizes role-specific salary configured in expected_salary_by_role (or role definition),
    falling back to global smart_screening expected_salary_egp / expected_salary_usd.
    """
    if profile is None:
        profile = load_profile()
    screening = profile.get("smart_screening", {})
    curr = (currency or "egp").strip().lower()
    global_fallback = screening.get(f"expected_salary_{curr}", 0) or (35000 if curr == "egp" else 1500)
    
    if not role_title:
        return global_fallback

    salary_by_role = screening.get("expected_salary_by_role") or {}
    rt_lower = role_title.strip().lower()

    # 1. Exact match against expected_salary_by_role keys
    for title, sal_map in salary_by_role.items():
        if title.strip().lower() == rt_lower and isinstance(sal_map, dict):
            val = sal_map.get(curr) or sal_map.get(curr.upper())
            if val is not None and int(val) > 0:
                return int(val)

    # 2. Case-insensitive substring match
    for title, sal_map in salary_by_role.items():
        t_clean = title.strip().lower()
        if t_clean and (t_clean in rt_lower or rt_lower in t_clean) and isinstance(sal_map, dict):
            val = sal_map.get(curr) or sal_map.get(curr.upper())
            if val is not None and int(val) > 0:
                return int(val)

    # 3. Check config ROLES if provided
    if config:
        roles = config.get("ROLES", [])
        for r in roles:
            t = r.get("title", "").strip().lower()
            terms = [term.lower() for term in r.get("english_terms", r.get("terms", []))]
            if (t and (t in rt_lower or rt_lower in t)) or any(term in rt_lower for term in terms):
                r_sal = r.get("expected_salary", {})
                if isinstance(r_sal, dict):
                    val = r_sal.get(curr) or r_sal.get(curr.upper())
                    if val is not None and int(val) > 0:
                        return int(val)
                r_title = r.get("title", "")
                if r_title in salary_by_role and isinstance(salary_by_role[r_title], dict):
                    val = salary_by_role[r_title].get(curr) or salary_by_role[r_title].get(curr.upper())
                    if val is not None and int(val) > 0:
                        return int(val)

    # 4. Token overlap match
    rt_tokens = set(re.split(r'[\s&/,\-\+_]+', rt_lower))
    best_role = None
    best_overlap = 0
    for title, sal_map in salary_by_role.items():
        if not isinstance(sal_map, dict):
            continue
        title_tokens = [w for w in re.split(r'[\s&/,\-\+_]+', title.lower()) if len(w) >= 3 and w not in {'and', 'the', 'for'}]
        overlap = sum(1 for tw in title_tokens if tw in rt_tokens)
        if overlap > best_overlap:
            best_overlap = overlap
            best_role = title

    if best_role and best_overlap > 0:
        val = salary_by_role[best_role].get(curr) or salary_by_role[best_role].get(curr.upper())
        if val is not None and int(val) > 0:
            return int(val)

    return global_fallback
