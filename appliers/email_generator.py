import os
import json
import logging
import time
from datetime import datetime
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, '.env'))
except ImportError:
    pass

from core.applicant_profile import load_profile, get_resume_for_role
from core.cv_parser import extract_text_from_file
from core.database import get_job_by_id
from core.email_signature import get_signature_text, get_signature_html
from core.job_utils import is_confidential_company

logger = logging.getLogger(__name__)

# Gemini client initialization
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
from core.gemini_client import get_gemini_client, generate_content_resilient

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

client = get_gemini_client()


# Clean, centralized prompt templates (easy to inspect, monitor, and tweak)
EMAIL_SYSTEM_PROMPT = (
    "You are a job application specialist drafting a direct, natural outreach email from a candidate to a recruiter or hiring manager.\n"
    "Write a concise email (90–130 words) in clear, professional, human English.\n\n"
    "TONE & STYLE:\n"
    "- Sound like a real, competent professional speaking directly to another professional—practical, confident, and grounded.\n"
    "- Use natural contractions (I'm, I've) where appropriate.\n"
    "- Use plain, direct verbs (built, worked with, shipped, led) instead of resume buzzwords (spearheaded, leveraged, orchestrated).\n"
    "- BANNED IDIOMS & CLICHÉS: Do NOT use colloquial idioms or slang. Never use AI cliches like 'I hope this email finds you well', 'testament', 'delve', 'plethora', 'synergy', 'thrilled to apply', 'esteemed team', or 'poised to'.\n\n"
    "SECTIONS & STRUCTURE:\n"
    "1. Salutation: Professional greeting on its own line (e.g., 'Dear Hiring Team,').\n"
    "2. Opening: Direct statement of application (e.g., 'I\\'m reaching out to apply for the [Role] position at [Company].' or omit company if confidential/unspecified), followed by a natural transition to the highlights (e.g., 'A few key highlights of how my background aligns with the role:').\n"
    "3. Key Highlights: 2–3 concise bullet points connecting real CV technical accomplishments and tools to the job needs.\n"
    "4. Closing: Exactly 1 low-friction sentence mentioning the attached CV (e.g., 'I\\'ve attached my resume for your review and would welcome the opportunity to discuss my fit.').\n\n"
    "CRITICAL FORMATTING:\n"
    "- Every section MUST be separated by a blank line (double newline).\n"
    "- Bullet points must each be on their own line with bullet markers (• or -).\n"
    "- Do not invent skills or experience not present in the CV.\n"
    "- Never refer to the company as 'Confidential' or use placeholder names. If the company is omitted or confidential, refer only to the position.\n"
    "- SUBJECT LINE: Generate the email subject in the separate 'subject' field. If a Subject Hint is provided (not 'None specified'), follow its format/wording and preserve any job codes/reference IDs, while replacing any placeholder tokens (e.g., [Your Name], <Your Name>, {Your Name}, [Role], etc.) with the actual Candidate Name or Position. Never leave bracketed placeholders in the subject. If no specific Subject Hint is provided, use 'Application: {Role} – {Candidate Name}' (omit name if not specified).\n"
    "- Do not include a subject line or signature block inside the email 'body' (subject goes in the separate 'subject' field; signature will be added manually; output only the email body)."
)

EMAIL_USER_PROMPT_TEMPLATE = """Write an email job application for the following position:

Position: {position}
Location: {location}
Candidate Name: {candidate_name}
Subject Hint: {subject_hint}

Job Description:
\"\"\"
{description}
\"\"\"

Candidate Resume Text:
\"\"\"
{cv_text}
\"\"\"
"""


class EmailDraftSchema(BaseModel):
    body: str = Field(description="The concise email application body from greeting to closing statement, without signature block.")
    subject: str = Field(description="Concise email subject line following any provided Subject Hint with placeholders like [Your Name] replaced by real values.")


from core.whatsapp_bot import notify_whatsapp_candidate


def generate_email_draft(
    job_id: Optional[str] = None,
    job_data: Optional[Dict[str, Any]] = None,
    force_regenerate: bool = False,
    user_instructions: Optional[str] = None,
    cv_path: Optional[str] = None
) -> Dict[str, Any]:
    """
    Generates a personalized, tailored email application draft for an active job opening.
    Uses Gemini API with candidate CV context and personal signature.
    If a draft was already generated and saved for this job, returns it without regenerating unless force_regenerate is True.
    """
    if not job_data and job_id:
        job_data = get_job_by_id(job_id)

    if not job_data:
        return {"status": "error", "message": f"Job not found for ID: {job_id}"}

    target_job_id = job_id or job_data.get("job_id")
    job_title = job_data.get("title", "Position")
    company = job_data.get("company", "Company")
    location = job_data.get("location", "")
    description = job_data.get("description", "")

    apply_payload = job_data.get("apply_payload", {})
    if isinstance(apply_payload, str):
        try:
            apply_payload = json.loads(apply_payload)
        except Exception:
            apply_payload = {}

    from core.apply_classifier import get_channel_payload
    email_payload = get_channel_payload(apply_payload, "email")
    recipient_email = email_payload.get("recipient_email") or apply_payload.get("recipient_email", "")
    subject_hint = email_payload.get("subject_hint") or apply_payload.get("subject_hint", "")

    # Track if cv_path was explicitly provided (not None)
    explicit_cv_path = cv_path is not None

    # Locate role-specific resume PDF
    if cv_path is None:
        # Check saved email for cv_path first, then fall back to role CV
        saved_email = apply_payload.get("generated_email")
        if saved_email and isinstance(saved_email, dict) and saved_email.get("cv_path"):
            cv_path = saved_email["cv_path"]
        else:
            cv_path = get_resume_for_role(job_title)

    # Check if a draft was already generated and saved to this job
    saved_email = apply_payload.get("generated_email")
    if not force_regenerate and not user_instructions and not explicit_cv_path and saved_email and isinstance(saved_email, dict) and saved_email.get("body"):
        logger.info(f"Using saved email draft for job {target_job_id}")
        return {
            "status": "success",
            "job_id": target_job_id,
            "recipient_email": saved_email.get("recipient_email") or recipient_email,
            "subject": saved_email.get("subject") or subject_hint or f"Application: {job_title}",
            "body": saved_email.get("body"),
            "raw_ai_body": saved_email.get("raw_ai_body") or saved_email.get("body", ""),
            "personal_signature": saved_email.get("personal_signature") or "",
            "is_saved": True,
            "generated_at": saved_email.get("generated_at"),
            "attached_cv": {
                "path": cv_path,
                "filename": os.path.basename(cv_path) if cv_path else None,
                "size_kb": round(os.path.getsize(cv_path) / 1024, 1) if cv_path and os.path.exists(cv_path) else 0,
                "exists": os.path.exists(cv_path) if cv_path else False
            }
        }

    # Load candidate profile
    profile = load_profile()
    personal_info = profile.get("personal_info", {})
    auto_apply = profile.get("auto_apply_settings", {})

    candidate_name = personal_info.get("full_name", "").strip()
    signature_text = get_signature_text(profile, target_role=job_title)
    signature_html = get_signature_html(profile, target_role=job_title)

    cv_text = ""
    if cv_path and os.path.exists(cv_path):
        try:
            cv_text = extract_text_from_file(cv_path)
        except Exception as e:
            logger.warning(f"Could not extract CV text from {cv_path}: {e}")

    # If no Gemini client, discard applying and notify via WhatsApp
    if not client:
        err_msg = "Gemini AI client is not initialized or API key is missing."
        logger.warning(f"Discarding email application for '{job_title}' at '{company}': {err_msg}")
        notify_whatsapp_candidate(
            f"⚠️ Discarded Email Application: AI is unavailable for '{job_title}' at {company}."
        )
        return {
            "status": "error",
            "reason": "ai_unavailable",
            "message": f"AI unavailable ({err_msg}). Application for '{job_title}' discarded.",
            "job_id": job_id,
            "recipient_email": recipient_email
        }

    is_confidential = is_confidential_company(company)
    target_position = job_title if is_confidential else f"{job_title} at {company}"

    # 1. Deterministic subject line
    default_subject = f"Application: {job_title} – {candidate_name}" if candidate_name else f"Application: {job_title}"
    clean_hint = (subject_hint or "").strip()

    # 2. Deterministic signature block from configuration
    signature = signature_text

    # 3. Simple, transparent prompt formatting
    user_prompt = EMAIL_USER_PROMPT_TEMPLATE.format(
        position=target_position,
        location=location or "Not specified",
        candidate_name=candidate_name or "Not specified",
        subject_hint=clean_hint or "None specified",
        description=description[:4000],
        cv_text=cv_text[:6000] if cv_text else "Technical background in software development and data science.",
    )

    # 4. Candidate tone & writing voice matching
    writing_style = profile.get("writing_style", {})
    tone = writing_style.get("tone", "").strip()
    sample_writing = writing_style.get("sample_writing", "").strip()
    if tone:
        user_prompt += f"\n\nPREFERRED TONE:\n{tone}"
    if sample_writing:
        user_prompt += (
            f"\n\nCANDIDATE AUTHENTIC WRITING STYLE SAMPLE:\n"
            f'"""\n{sample_writing}\n"""\n'
            f"Please reflect the natural cadence, phrasing style, and authentic voice shown in this sample."
        )

    if user_instructions and user_instructions.strip():
        user_prompt += (
            f"\n\nADDITIONAL USER INSTRUCTIONS/FOCUS:\n"
            f"{user_instructions.strip()}\n"
            f"Please adhere strictly to these instructions."
        )

    parsed_draft = None
    last_error = None

    try:
        response, _ = generate_content_resilient(
            client=client,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=EMAIL_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=EmailDraftSchema,
                temperature=0.2
            ) if types else None,
            preferred_model="gemini-flash-lite-latest",
        )
        parsed_draft = json.loads(response.text)
    except Exception as e:
        last_error = str(e)
        logger.warning(f"Gemini draft generation failed: {e}")

    if not parsed_draft:
        err_msg = f"All Gemini models failed ({last_error})."
        logger.warning(f"Discarding email application for '{job_title}' at '{company}': {err_msg}")
        notify_whatsapp_candidate(
            f"⚠️ Discarded Email Application: AI generation failed for '{job_title}' at {company} ({last_error})."
        )
        return {
            "status": "error",
            "reason": "ai_unavailable",
            "message": f"AI generation failed ({err_msg}). Application for '{job_title}' discarded.",
            "job_id": job_id,
            "recipient_email": recipient_email
        }

    subject = (parsed_draft.get('subject') or '').strip() or default_subject
    raw_body = parsed_draft.get('body', '').strip()
    full_body = f"{raw_body}\n\n{signature}" if signature else raw_body
    now_iso = datetime.now().isoformat()

    # Automatically save generated draft to the job so it won't need regeneration
    if target_job_id:
        from core.database import save_job_generated_content
        save_job_generated_content(
            job_id=target_job_id,
            generated_email={
                "subject": subject,
                "body": full_body,
                "raw_ai_body": raw_body,
                "recipient_email": recipient_email,
                "personal_signature": signature_html or signature,
                "generated_at": now_iso,
                "cv_path": cv_path
            }
        )

    return {
        "status": "success",
        "job_id": target_job_id,
        "recipient_email": recipient_email,
        "subject": subject,
        "body": full_body,
        "raw_ai_body": raw_body,
        "personal_signature": signature_html or signature,
        "is_saved": False,
        "generated_at": now_iso,
        "attached_cv": {
            "path": cv_path,
            "filename": os.path.basename(cv_path) if cv_path else None,
            "size_kb": round(os.path.getsize(cv_path) / 1024, 1) if cv_path and os.path.exists(cv_path) else 0,
            "exists": os.path.exists(cv_path) if cv_path else False
        }
    }