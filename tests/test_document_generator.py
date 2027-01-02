import io
import os
import tempfile
import unittest

from docx import Document
from pypdf import PdfReader

from core.document_generator import (
    generate_cover_letter_docx,
    generate_cover_letter_pdf,
    save_cover_letter,
)


SAMPLE_CANDIDATE = {
    "full_name": "Mohamed Hussein",
    "email": "mohamed@example.com",
    "phone": "+20 100 000 0000",
    "city": "Cairo",
    "country": "Egypt",
    "linkedin_url": "https://linkedin.com/in/mohamed",
    "github_url": "https://github.com/mohamed",
}

SAMPLE_BODY = (
    "Dear Hiring Team,\n\n"
    "I built production computer vision pipelines using PyTorch and CUDA — reducing inference latency by 35%.\n\n"
    "I would welcome the opportunity to contribute to your AI engineering team."
)


class TestDocumentGenerator(unittest.TestCase):
    def test_generate_cover_letter_pdf_returns_valid_readable_pdf(self):
        pdf_bytes = generate_cover_letter_pdf(
            SAMPLE_CANDIDATE,
            "Acme AI",
            SAMPLE_BODY,
            hiring_manager="Jane Doe",
            job_title="AI Engineer",
            date_str="December 1, 2026",
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 1)
        text = "\n".join(page.extract_text() for page in reader.pages)
        self.assertIn("Mohamed Hussein", text)
        self.assertIn("mohamed@example.com", text)
        self.assertIn("Acme AI", text)
        self.assertIn("Re: AI Engineer", text)
        self.assertIn("Sincerely,", text)

    def test_generate_cover_letter_docx_returns_valid_readable_docx(self):
        docx_bytes = generate_cover_letter_docx(
            SAMPLE_CANDIDATE,
            "Acme AI",
            SAMPLE_BODY,
            hiring_manager="Jane Doe",
            job_title="AI Engineer",
            date_str="December 1, 2026",
        )
        self.assertTrue(docx_bytes.startswith(b"PK"))

        doc = Document(io.BytesIO(docx_bytes))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Mohamed Hussein", full_text)
        self.assertIn("Cairo, Egypt", full_text)
        self.assertIn("Acme AI", full_text)
        self.assertIn("Re: AI Engineer", full_text)
        self.assertIn("Sincerely,", full_text)

    def test_save_cover_letter_writes_files_and_rejects_invalid_format(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, "nested", "cover_letter.pdf")
            docx_path = os.path.join(tmpdir, "nested", "cover_letter.docx")

            save_cover_letter(pdf_path, SAMPLE_CANDIDATE, "Acme AI", SAMPLE_BODY, fmt="pdf")
            save_cover_letter(docx_path, SAMPLE_CANDIDATE, "Acme AI", SAMPLE_BODY, fmt="docx")

            self.assertTrue(os.path.isfile(pdf_path))
            self.assertTrue(os.path.isfile(docx_path))

            with self.assertRaises(ValueError):
                save_cover_letter(
                    os.path.join(tmpdir, "bad.txt"),
                    SAMPLE_CANDIDATE,
                    "Acme AI",
                    SAMPLE_BODY,
                    fmt="txt",
                )


if __name__ == "__main__":
    unittest.main()
