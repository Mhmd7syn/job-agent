import io
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from fpdf import FPDF


_UNICODE_REPLACEMENTS = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "*",
    "\u2026": "...",
    "\u00a0": " ",
}


def _sanitize_pdf_text(text: str) -> str:
    """Normalize common Unicode punctuation to latin-1 safe characters for core PDF fonts."""
    for src, dst in _UNICODE_REPLACEMENTS.items():
        text = text.replace(src, dst)
    return text.encode("latin-1", errors="replace").decode("latin-1")


def _extract_contact_lines(candidate: Dict[str, Any]) -> tuple[str, List[str]]:
    """Build candidate name and contact metadata lines from a PersonalInfo-like dict."""
    full_name = (candidate.get("full_name") or "").strip()
    if not full_name:
        first = (candidate.get("first_name") or "").strip()
        last = (candidate.get("last_name") or "").strip()
        full_name = f"{first} {last}".strip() or "Candidate"

    location = (candidate.get("location") or "").strip()
    if not location:
        city = (candidate.get("city") or "").strip()
        country = (candidate.get("country") or "").strip()
        location = ", ".join(part for part in (city, country) if part)

    primary_parts = [
        part
        for part in (
            (candidate.get("email") or "").strip(),
            (candidate.get("phone") or "").strip(),
            location,
        )
        if part
    ]
    link_parts = [
        part
        for part in (
            (candidate.get("linkedin_url") or "").strip(),
            (candidate.get("github_url") or "").strip(),
        )
        if part
    ]

    lines: List[str] = []
    if primary_parts:
        lines.append(" | ".join(primary_parts))
    if link_parts:
        lines.append(" | ".join(link_parts))
    return full_name, lines


def _split_paragraphs(body: str) -> List[str]:
    """Split cover letter body text into clean non-empty paragraphs."""
    normalized = (body or "").replace("\r\n", "\n").strip()
    if not normalized:
        return []
    blocks = re.split(r"\n\s*\n", normalized)
    return [re.sub(r"\s*\n\s*", " ", block).strip() for block in blocks if block.strip()]


def _has_signoff(paragraphs: List[str]) -> bool:
    """Check whether the final paragraphs already include a closing sign-off."""
    if not paragraphs:
        return False
    tail = " ".join(paragraphs[-2:]).lower()
    return any(
        phrase in tail
        for phrase in ("sincerely,", "best regards,", "regards,", "kind regards,", "respectfully,")
    )


def generate_cover_letter_pdf(
    candidate: Dict[str, Any],
    company: str,
    body: str,
    *,
    hiring_manager: str = "Hiring Manager",
    job_title: str = "",
    date_str: Optional[str] = None,
) -> bytes:
    """Generate a formatted 1-page-oriented cover letter PDF and return its bytes."""
    full_name, contact_lines = _extract_contact_lines(candidate)
    formatted_date = date_str or datetime.now().strftime("%B %d, %Y")
    paragraphs = _split_paragraphs(body)

    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(left=20, top=18, right=20)
    pdf.add_page()

    # Candidate Header
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(25, 35, 55)
    pdf.cell(0, 8, _sanitize_pdf_text(full_name), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(90, 98, 110)
    for line in contact_lines:
        pdf.cell(0, 5, _sanitize_pdf_text(line), new_x="LMARGIN", new_y="NEXT")

    pdf.ln(3)
    y = pdf.get_y()
    pdf.set_draw_color(200, 206, 214)
    pdf.line(20, y, 190, y)
    pdf.ln(6)

    # Date & Employer Block
    pdf.set_font("Helvetica", "", 10.5)
    pdf.set_text_color(40, 44, 52)
    pdf.cell(0, 5.5, _sanitize_pdf_text(formatted_date), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    if hiring_manager:
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.cell(0, 5.5, _sanitize_pdf_text(hiring_manager), new_x="LMARGIN", new_y="NEXT")
    if company:
        pdf.set_font("Helvetica", "", 10.5)
        pdf.cell(0, 5.5, _sanitize_pdf_text(company), new_x="LMARGIN", new_y="NEXT")
    if job_title:
        pdf.set_font("Helvetica", "I", 10)
        pdf.set_text_color(80, 88, 100)
        pdf.cell(0, 5.5, _sanitize_pdf_text(f"Re: {job_title}"), new_x="LMARGIN", new_y="NEXT")

    pdf.ln(5)

    # Body Paragraphs
    pdf.set_font("Helvetica", "", 10.5)
    pdf.set_text_color(30, 34, 40)
    for para in paragraphs:
        pdf.multi_cell(0, 5.5, _sanitize_pdf_text(para))
        pdf.ln(3.5)

    # Sign-off
    if not _has_signoff(paragraphs):
        pdf.ln(2)
        pdf.cell(0, 5.5, "Sincerely,", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.cell(0, 5.5, _sanitize_pdf_text(full_name), new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())


def generate_cover_letter_docx(
    candidate: Dict[str, Any],
    company: str,
    body: str,
    *,
    hiring_manager: str = "Hiring Manager",
    job_title: str = "",
    date_str: Optional[str] = None,
) -> bytes:
    """Generate a formatted cover letter DOCX document and return its bytes."""
    full_name, contact_lines = _extract_contact_lines(candidate)
    formatted_date = date_str or datetime.now().strftime("%B %d, %Y")
    paragraphs = _split_paragraphs(body)

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.8)
        section.bottom_margin = Inches(0.8)
        section.left_margin = Inches(0.9)
        section.right_margin = Inches(0.9)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(11)
    normal_style.font.color.rgb = RGBColor(30, 34, 40)

    # Candidate Header
    name_para = doc.add_paragraph()
    name_para.paragraph_format.space_after = Pt(2)
    name_run = name_para.add_run(full_name)
    name_run.bold = True
    name_run.font.size = Pt(16)
    name_run.font.color.rgb = RGBColor(25, 35, 55)

    for idx, line in enumerate(contact_lines):
        c_para = doc.add_paragraph()
        c_para.paragraph_format.space_before = Pt(0)
        c_para.paragraph_format.space_after = Pt(8 if idx == len(contact_lines) - 1 else 2)
        c_run = c_para.add_run(line)
        c_run.font.size = Pt(9.5)
        c_run.font.color.rgb = RGBColor(90, 98, 110)

    # Date & Employer Block
    date_para = doc.add_paragraph(formatted_date)
    date_para.paragraph_format.space_after = Pt(6)

    if hiring_manager:
        hm_para = doc.add_paragraph()
        hm_para.paragraph_format.space_after = Pt(1)
        hm_run = hm_para.add_run(hiring_manager)
        hm_run.bold = True

    if company:
        comp_para = doc.add_paragraph(company)
        comp_para.paragraph_format.space_after = Pt(2 if job_title else 10)

    if job_title:
        role_para = doc.add_paragraph()
        role_para.paragraph_format.space_after = Pt(10)
        role_run = role_para.add_run(f"Re: {job_title}")
        role_run.italic = True
        role_run.font.color.rgb = RGBColor(80, 88, 100)

    # Body Paragraphs
    for para in paragraphs:
        p = doc.add_paragraph(para)
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.15

    # Sign-off
    if not _has_signoff(paragraphs):
        closing = doc.add_paragraph("Sincerely,")
        closing.paragraph_format.space_before = Pt(6)
        closing.paragraph_format.space_after = Pt(12)

        sig_para = doc.add_paragraph()
        sig_run = sig_para.add_run(full_name)
        sig_run.bold = True

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def save_cover_letter(
    output_path: str,
    candidate: Dict[str, Any],
    company: str,
    body: str,
    *,
    fmt: str = "pdf",
    hiring_manager: str = "Hiring Manager",
    job_title: str = "",
    date_str: Optional[str] = None,
) -> str:
    """Render a cover letter in 'pdf' or 'docx' format and write it to output_path."""
    normalized_fmt = (fmt or "pdf").strip().lower()
    if normalized_fmt == "pdf":
        data = generate_cover_letter_pdf(
            candidate,
            company,
            body,
            hiring_manager=hiring_manager,
            job_title=job_title,
            date_str=date_str,
        )
    elif normalized_fmt == "docx":
        data = generate_cover_letter_docx(
            candidate,
            company,
            body,
            hiring_manager=hiring_manager,
            job_title=job_title,
            date_str=date_str,
        )
    else:
        raise ValueError(f"Unsupported cover letter format: {fmt!r}. Expected 'pdf' or 'docx'.")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(data)
    return output_path
