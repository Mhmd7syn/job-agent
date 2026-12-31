import os
import json
import re
import logging
import time
import urllib.parse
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
from core.job_utils import normalize_phone_number, is_confidential_company
from core.whatsapp_bot import notify_whatsapp_candidate

logger = logging.getLogger(__name__)

# Gemini client initialization
from core.gemini_client import get_gemini_client, generate_content_resilient

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

client = get_gemini_client()


class WhatsAppPitchSchema(BaseModel):
    greeting: str = Field(
        default="",
        description="Polite personalized greeting to recruiter or hiring team (e.g. 'Hello Eraasoft Hiring Team,')."
    )
    introduction: str = Field(
        default="",
        description="Direct 1-line opener stating you're reaching out regarding the specific role."
    )
    key_highlights_used: list[str] = Field(
        default=[],
        description="2-3 brief bullet highlights of real skills or projects from the candidate's CV."
    )
    closing_and_attachment: str = Field(
        default="",
        description="Call to action explicitly noting that the CV is attached as a PDF, with a polite close."
    )
    signature: str = Field(
        default="",
        description="Sign-off with candidate's full name, email, phone, and LinkedIn profile."
    )
    pitch: str = Field(
        description="The complete structured outreach message strictly in professional English with double line breaks (\\n\\n) between paragraphs."
    )


def format_whatsapp_pitch(
    raw_pitch: str,
    candidate_name: str = "",
    cv_filename: Optional[str] = None,
    candidate_phone: str = "",
    candidate_email: str = "",
    linkedin_url: str = "",
) -> str:
    """
    Enforces clean, structured multi-paragraph formatting for WhatsApp messages:
    1. Greeting (e.g. 'Hello Eraasoft Hiring Team,')
    2. Short Introduction (e.g. "I'm reaching out regarding the role...")
    3. 2-3 Bullet Achievements (each starting with '• ')
    4. Call to Action + Explicit CV attachment mention
    5. Professional Sign-off & Contact signature
    
    Guarantees double line breaks (\\n\\n) separate distinct logical paragraphs,
    repairing single-block or collapsed text from LLMs.
    """
    text = (raw_pitch or "").replace("\r\n", "\n").strip()
    if not text:
        return ""

    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', text) if p.strip()]

    # If the text is collapsed into a single or 2 lines without paragraph breaks
    if len(paragraphs) <= 2 and len(text.splitlines()) <= 2:
        greeting = ""
        sign_off = ""
        body = text

        gm = re.match(r'^(Dear [^,\n]+|Hello [^,\n]+|Hi [^,\n]+|Greetings [^,\n]+)[,:]?\s*', body, re.IGNORECASE)
        if gm:
            greeting = gm.group(1).strip()
            if not greeting.endswith(","):
                greeting += ","
            body = body[gm.end():].strip()

        sm = re.search(r'\s*(Best regards|Warm regards|Regards|Sincerely|Thank you|Thanks)[,:\s]+(.*)$', body, re.IGNORECASE | re.DOTALL)
        if sm:
            sign_off_phrase = sm.group(1).strip()
            sign_off_rest = sm.group(2).strip()
            sign_off = f"{sign_off_phrase},\n{sign_off_rest}" if sign_off_rest else f"{sign_off_phrase},\n{candidate_name}"
            body = body[:sm.start()].strip()
        elif candidate_name:
            contact_line = " | ".join(c for c in [candidate_phone, candidate_email, linkedin_url] if c)
            sign_off = f"Best regards,\n{candidate_name}" + (f"\n{contact_line}" if contact_line else "")

        bullet_items = []
        raw_bullets = re.findall(r'(?:^|\n|[.!?]\s*)([•\-\*]\s*[^•\-\*\n]+)', body)
        if raw_bullets:
            for b in raw_bullets:
                clean_b = b.lstrip("•-* ").strip()
                if clean_b:
                    bullet_items.append(clean_b)
            non_bullet = re.sub(r'[•\-\*]\s*[^•\-\*\n]+', ' ', body)
            sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', non_bullet) if s.strip()]
        else:
            sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', body) if s.strip()]

        if not bullet_items and len(sentences) >= 3:
            intro_sentence = sentences[0]
            closing_candidates = [s for s in sentences[1:] if any(k in s.lower() for k in ["attach", "resume", "cv", "chat", "connect", "forward"])]
            if closing_candidates:
                closing_sentence = " ".join(closing_candidates)
                mid_sentences = [s for s in sentences[1:] if s not in closing_candidates]
            else:
                closing_sentence = sentences[-1]
                mid_sentences = sentences[1:-1]
            bullet_items = mid_sentences
        elif not bullet_items:
            intro_sentence = sentences[0] if sentences else ""
            closing_sentence = " ".join(sentences[1:]) if len(sentences) > 1 else ""
        else:
            intro_sentence = sentences[0] if sentences else ""
            closing_sentence = " ".join(sentences[1:]) if len(sentences) > 1 else ""

        if not any(k in (closing_sentence + " " + intro_sentence).lower() for k in ["attach", "resume", "cv"]):
            cv_note = f"I've attached my resume ({cv_filename or 'PDF'}) for your review."
            closing_sentence = f"{closing_sentence} {cv_note}".strip() if closing_sentence else cv_note

        parts = []
        if greeting:
            parts.append(greeting)
        if intro_sentence:
            parts.append(intro_sentence)
        if bullet_items:
            bullets_str = "\n".join(f"• {b.lstrip('•-* ').strip()}" for b in bullet_items)
            parts.append(bullets_str)
        if closing_sentence:
            parts.append(closing_sentence)
        if sign_off:
            parts.append(sign_off)

        return "\n\n".join(parts)

    cleaned_paras = []
    has_attachment_mention = False

    for idx, p in enumerate(paragraphs):
        lines = [line.strip() for line in p.splitlines() if line.strip()]
        if not lines:
            continue
        if any(line.startswith(("•", "-", "*")) for line in lines):
            reformatted_bullets = []
            for line in lines:
                reformatted_bullets.append(f"• {line.lstrip('•-* ').strip()}")
            cleaned_paras.append("\n".join(reformatted_bullets))
        else:
            cleaned_paras.append("\n".join(lines))

        if any(k in p.lower() for k in ["attach", "resume", "cv"]):
            has_attachment_mention = True

    if not has_attachment_mention and len(cleaned_paras) >= 2:
        cv_note = f"I have attached my resume ({cv_filename or 'PDF'}) for your review."
        cleaned_paras.insert(-1, cv_note)

    return "\n\n".join(cleaned_paras)


def build_wa_me_url(phone: str, text: str) -> str:
    """Builds standard wa.me web redirect link."""
    clean_phone = normalize_phone_number(phone)
    encoded_text = urllib.parse.quote(text)
    if clean_phone:
        return f"https://wa.me/{clean_phone}?text={encoded_text}"
    return f"https://wa.me/?text={encoded_text}"


def build_whatsapp_web_url(phone: str, text: str) -> str:
    """Builds direct WhatsApp Web link."""
    clean_phone = normalize_phone_number(phone)
    encoded_text = urllib.parse.quote(text)
    if clean_phone:
        return f"https://web.whatsapp.com/send?phone={clean_phone}&text={encoded_text}"
    return f"https://web.whatsapp.com/send?text={encoded_text}"



def generate_fallback_pitch(
    job_title: str,
    company: str,
    candidate_name: str,
    cv_path: Optional[str] = None,
    candidate_phone: str = "",
    candidate_email: str = "",
    linkedin_url: str = ""
) -> Dict[str, Any]:
    """Generates a reliable, professional English pitch when Gemini AI is unavailable."""
    comp_display = company if company and company.lower() != "unknown" else "the Hiring Team"

    raw_fallback = (
        f"Hello Hiring Team at {comp_display},\n\n"
        f"I'm reaching out regarding the {job_title} role.\n\n"
        "• Relevant hands-on technical experience matching the core requirements\n"
        "• Proven track record delivering software and data solutions\n\n"
        "I have attached my resume (PDF) for your review. Looking forward to discussing how my experience can benefit your team.\n\n"
        f"Best regards,\n{candidate_name}"
    )

    contact_bits = [c for c in [candidate_phone, candidate_email, linkedin_url] if c]
    if contact_bits:
        raw_fallback += "\n" + " | ".join(contact_bits)

    cv_filename = os.path.basename(cv_path) if cv_path else "Resume.pdf"
    pitch_text = format_whatsapp_pitch(
        raw_fallback,
        candidate_name=candidate_name,
        cv_filename=cv_filename,
        candidate_phone=candidate_phone,
        candidate_email=candidate_email,
        linkedin_url=linkedin_url
    )

    return {
        "status": "success",
        "engine": "heuristic_fallback",
        "pitch": pitch_text.strip(),
        "key_highlights_used": [
            "Tailored background matching target role",
            "Attached comprehensive CV"
        ],
        "attached_cv": {
            "path": cv_path,
            "filename": os.path.basename(cv_path) if cv_path else None,
            "size_kb": round(os.path.getsize(cv_path) / 1024, 1) if cv_path and os.path.exists(cv_path) else 0,
            "exists": os.path.exists(cv_path) if cv_path else False
        }
    }


WHATSAPP_SYSTEM_PROMPT = (
    "You are a job application specialist drafting a direct, natural WhatsApp outreach message from a candidate to a recruiter or hiring manager.\n"
    "Write a concise message (50–80 words) in clear, professional, human English.\n\n"
    "TONE & STYLE:\n"
    "- Sound like a real, competent professional speaking directly to another professional—practical, confident, and grounded.\n"
    "- Use natural contractions (I'm, I've) where appropriate.\n"
    "- Use plain, direct verbs (built, worked with, shipped, led) instead of resume buzzwords (spearheaded, leveraged, orchestrated).\n"
    "- BANNED IDIOMS & CLICHÉS: Do NOT use colloquial idioms or slang. Never use AI cliches like 'I hope this finds you well', 'testament', 'delve', 'plethora', 'synergy', 'thrilled to apply', 'esteemed team', or 'poised to'.\n\n"
    "SECTIONS & STRUCTURE:\n"
    "1. Salutation: Professional greeting on its own line (e.g., 'Hello Hiring Team,').\n"
    "2. Opening: Direct statement of application (e.g., 'I\\'m reaching out to apply for the [Role] position at [Company].' or omit company if confidential/unspecified), followed by a natural transition to the highlights.\n"
    "3. Key Highlights: 2–3 concise bullet points connecting real CV technical accomplishments and tools to the job needs.\n"
    "4. Closing: Exactly 1 low-friction sentence mentioning the attached CV (e.g., 'I\\'ve attached my resume for your review and would welcome the opportunity to discuss my fit.').\n\n"
    "CRITICAL FORMATTING:\n"
    "- Every section MUST be separated by a blank line (double newline).\n"
    "- Bullet points must each be on their own line with bullet markers (• or -).\n"
    "- Do not invent skills or experience not present in the CV.\n"
    "- Never refer to the company as 'Confidential' or use placeholder names. If the company is omitted or confidential, refer only to the position.\n"
    "- Do not include a signature block inside the message 'pitch' (signature will be appended deterministically from configuration; output only the message body)."
)

WHATSAPP_USER_PROMPT_TEMPLATE = """Write a WhatsApp job application message for the following position:

Position: {position}
Location: {location}
Candidate Name: {candidate_name}

Job Description:
\"\"\"
{description}
\"\"\"

Candidate Resume Text:
\"\"\"
{cv_text}
\"\"\"
"""


def _build_whatsapp_signature(personal_info: Dict[str, Any]) -> str:
    """Builds a simple plain-text sign-off for WhatsApp (never uses the HTML email signature)."""
    name = (personal_info.get("full_name") or "").strip()
    contact_bits = [
        (personal_info.get("phone") or "").strip(),
        (personal_info.get("email") or "").strip(),
        (personal_info.get("linkedin_url") or "").strip(),
    ]
    contact_line = " | ".join(b for b in contact_bits if b)
    if not name and not contact_line:
        return ""
    lines = ["Best regards,"]
    if name:
        lines.append(name)
    if contact_line:
        lines.append(contact_line)
    return "\n".join(lines)


def generate_whatsapp_pitch(
    job_id: Optional[str] = None,
    job_data: Optional[Dict[str, Any]] = None,
    force_regenerate: bool = False,
    user_instructions: Optional[str] = None,
    cv_path: Optional[str] = None
) -> Dict[str, Any]:
    """
    Generates a tailored, high-converting recruiter WhatsApp outreach pitch strictly in English.
    Extracts candidate profile context and matched role CV text from configuration.
    If a pitch was already generated and saved for this job, returns it without regenerating unless force_regenerate is True.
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
    wa_payload = get_channel_payload(apply_payload, "whatsapp")
    phone = wa_payload.get("phone") or apply_payload.get("phone", "")
    whatsapp_url = wa_payload.get("whatsapp_url") or apply_payload.get("whatsapp_url", "")
    normalized_phone = normalize_phone_number(phone)

    # Track if cv_path was explicitly provided (not None)
    explicit_cv_path = cv_path is not None

    # Locate role-specific resume PDF
    if cv_path is None:
        # Check saved WhatsApp pitch for cv_path first, then fall back to role CV
        saved_whatsapp = apply_payload.get("generated_whatsapp")
        if saved_whatsapp and isinstance(saved_whatsapp, dict) and saved_whatsapp.get("cv_path"):
            cv_path = saved_whatsapp["cv_path"]
        else:
            cv_path = get_resume_for_role(job_title)

    # Check if a WhatsApp pitch was already generated and saved to this job
    saved_whatsapp = apply_payload.get("generated_whatsapp")
    if not force_regenerate and not user_instructions and not explicit_cv_path and saved_whatsapp and isinstance(saved_whatsapp, dict) and saved_whatsapp.get("pitch"):
        logger.info(f"Using saved WhatsApp pitch for job {target_job_id}")
        pitch_text = saved_whatsapp.get("pitch", "")
        return {
            "status": "success",
            "engine": saved_whatsapp.get("engine", "saved"),
            "pitch": pitch_text,
            "raw_ai_body": saved_whatsapp.get("raw_ai_body") or pitch_text,
            "personal_signature": saved_whatsapp.get("personal_signature") or "",
            "key_highlights_used": saved_whatsapp.get("key_highlights_used", []),
            "phone": saved_whatsapp.get("phone") or normalized_phone,
            "whatsapp_url": saved_whatsapp.get("whatsapp_url") or whatsapp_url or (f"https://wa.me/{normalized_phone}" if normalized_phone else ""),
            "wa_me_url": build_wa_me_url(normalized_phone, pitch_text),
            "web_url": build_whatsapp_web_url(normalized_phone, pitch_text),
            "is_saved": True,
            "generated_at": saved_whatsapp.get("generated_at"),
            "attached_cv": {
                "path": cv_path,
                "filename": os.path.basename(cv_path) if cv_path else None,
                "size_kb": round(os.path.getsize(cv_path) / 1024, 1) if cv_path and os.path.exists(cv_path) else 0,
                "exists": os.path.exists(cv_path) if cv_path else False
            },
            "job_id": target_job_id
        }

    # Load candidate profile
    profile = load_profile()
    personal_info = profile.get("personal_info", {})
    candidate_name = personal_info.get("full_name", "").strip()
    signature_text = _build_whatsapp_signature(personal_info)

    cv_text = ""
    if cv_path and os.path.exists(cv_path):
        try:
            cv_text = extract_text_from_file(cv_path)
        except Exception as e:
            logger.warning(f"Could not extract CV text from {cv_path}: {e}")

    # If no Gemini client, discard applying and notify via WhatsApp
    if not client:
        err_msg = "Gemini AI client is not initialized or API key is missing."
        logger.warning(f"Discarding WhatsApp application for '{job_title}' at '{company}': {err_msg}")
        notify_whatsapp_candidate(
            f"⚠️ Discarded WhatsApp Application: AI is unavailable for '{job_title}' at {company}."
        )
        return {
            "status": "error",
            "reason": "ai_unavailable",
            "message": f"AI unavailable ({err_msg}). Application for '{job_title}' discarded.",
            "job_id": job_id,
            "phone": normalized_phone
        }

    is_confidential = is_confidential_company(company)
    target_position = job_title if is_confidential else f"{job_title} at {company}"

    # Simple plain-text sign-off (does not use HTML email signature)
    signature = signature_text

    user_prompt = WHATSAPP_USER_PROMPT_TEMPLATE.format(
        position=target_position,
        location=location or "Not specified",
        candidate_name=candidate_name or "Not specified",
        description=description[:4000],
        cv_text=cv_text[:6000] if cv_text else "Technical background in software development, data science, machine learning, and training.",
    )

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

    try:
        response, model_used = generate_content_resilient(
            client=client,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=WHATSAPP_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=WhatsAppPitchSchema,
                temperature=0.2,
            ) if types else None,
            preferred_model="gemini-flash-lite-latest",
        )
        parsed = json.loads(response.text)
        raw_pitch = parsed.get("pitch", "").strip()
        highlights = parsed.get("key_highlights_used", [])

        # If subfields were generated, assemble fallback if raw_pitch collapsed
        greeting_sub = parsed.get("greeting", "").strip()
        intro_sub = parsed.get("introduction", "").strip()
        closing_sub = parsed.get("closing_and_attachment", "").strip()

        if (not raw_pitch or len(raw_pitch.split("\n\n")) < 3) and greeting_sub and intro_sub and closing_sub:
            bullets_text = "\n".join(f"• {h.lstrip('•-* ').strip()}" for h in highlights if h.strip())
            raw_pitch = f"{greeting_sub}\n\n{intro_sub}\n\n{bullets_text}\n\n{closing_sub}"

        raw_body = raw_pitch.strip()
        full_pitch = f"{raw_body}\n\n{signature}" if signature else raw_body

        now_iso = datetime.now().isoformat()
        if target_job_id:
            from core.database import save_job_generated_content
            save_job_generated_content(
                job_id=target_job_id,
                generated_whatsapp={
                    "pitch": full_pitch,
                    "raw_ai_body": raw_body,
                    "personal_signature": signature,
                    "key_highlights_used": highlights,
                    "phone": normalized_phone,
                    "whatsapp_url": whatsapp_url or (f"https://wa.me/{normalized_phone}" if normalized_phone else ""),
                    "engine": f"gemini ({model_used})",
                    "generated_at": now_iso,
                    "cv_path": cv_path
                }
            )

        return {
            "status": "success",
            "engine": f"gemini ({model_used})",
            "pitch": full_pitch,
            "raw_ai_body": raw_body,
            "personal_signature": signature,
            "key_highlights_used": highlights,
            "phone": normalized_phone,
            "whatsapp_url": whatsapp_url or (f"https://wa.me/{normalized_phone}" if normalized_phone else ""),
            "wa_me_url": build_wa_me_url(normalized_phone, full_pitch),
            "web_url": build_whatsapp_web_url(normalized_phone, full_pitch),
            "is_saved": False,
            "generated_at": now_iso,
            "attached_cv": {
                "path": cv_path,
                "filename": os.path.basename(cv_path) if cv_path else None,
                "size_kb": round(os.path.getsize(cv_path) / 1024, 1) if cv_path and os.path.exists(cv_path) else 0,
                "exists": os.path.exists(cv_path) if cv_path else False
            },
            "job_id": target_job_id
        }
    except Exception as e:
        err_msg = f"All Gemini models failed ({e})."
        logger.warning(f"Discarding WhatsApp application for '{job_title}' at '{company}': {err_msg}")
        notify_whatsapp_candidate(
            f"⚠️ Discarded WhatsApp Application: AI generation failed for '{job_title}' at {company} ({e})."
        )
        return {
            "status": "error",
            "reason": "ai_unavailable",
            "message": f"AI generation failed ({err_msg}). Application for '{job_title}' discarded.",
            "job_id": job_id,
            "phone": normalized_phone
        }
