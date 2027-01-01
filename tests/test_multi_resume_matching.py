import os
import tempfile
import unittest
from unittest.mock import patch

from core.job_utils import score_job_dict
from core.role_keywords import get_resume_keyword_vocabularies, get_resumes_by_role
from core.skill_ontology import ontology
from core.scorer import (
    extract_job_required_skills,
    rank_resumes_for_job,
    score_resume_ats_overlap,
    tag_best_matching_resume,
)


class TestMultiResumeMatching(unittest.TestCase):
    def test_extract_job_required_skills_canonicalizes_and_includes_extra_skills(self):
        job = {
            "title": "Computer Vision Engineer",
            "description": "Experience with PyTorch, OpenCV, LangGraph, and Kubernetes required.",
        }
        skills = extract_job_required_skills(job, candidate_skills=["langgraph", "docker"])
        self.assertIn("pytorch", skills)
        self.assertIn("opencv", skills)
        self.assertIn("langgraph", skills)
        self.assertIn(ontology.get_canonical_skill("kubernetes"), skills)
        self.assertNotIn("docker", skills)

    def test_score_resume_ats_overlap_calculates_percentage_matched_and_missing(self):
        job = {
            "title": "AI Engineer",
            "description": "Build RAG systems with Python, PyTorch, LangChain, and Docker.",
        }
        job_skills = ["python", "pytorch", "rag", "langchain", "docker"]
        result = score_resume_ats_overlap(
            job,
            resume_keywords=["Python", "PyTorch", "RAG", "TensorFlow"],
            job_skills=job_skills,
        )
        self.assertEqual(result["matched_keywords"], ["python", "pytorch", "rag"])
        self.assertEqual(result["missing_keywords"], ["langchain", "docker"])
        self.assertEqual(result["matched_count"], 3)
        self.assertEqual(result["total_job_keywords"], 5)
        self.assertEqual(result["overlap_pct"], 60.0)

    def test_score_resume_ats_overlap_empty_job_skills_returns_zero(self):
        result = score_resume_ats_overlap(
            {"title": "Generalist", "description": ""},
            resume_keywords=["python"],
            job_skills=[],
        )
        self.assertEqual(result["overlap_pct"], 0.0)
        self.assertEqual(result["matched_keywords"], [])
        self.assertEqual(result["missing_keywords"], [])

    def test_rank_resumes_for_job_selects_highest_affinity_resume(self):
        job = {
            "title": "Data Analyst",
            "description": "Looking for SQL, Power BI, DAX, Excel, and ETL dashboards.",
        }
        resumes = {
            "AI Engineer": {
                "role_title": "AI Engineer",
                "resume_path": "resumes/ai_cv.pdf",
                "keywords": ["python", "pytorch", "llm", "rag", "fastapi"],
            },
            "Data Analyst": {
                "role_title": "Data Analyst",
                "resume_path": "resumes/da_cv.pdf",
                "keywords": ["sql", "power bi", "dax", "excel", "etl", "dashboards"],
            },
        }
        ranking = rank_resumes_for_job(job, resumes_override=resumes)
        self.assertEqual(ranking["best_matching_resume_path"], "resumes/da_cv.pdf")
        self.assertEqual(ranking["best_matching_role"], "Data Analyst")
        self.assertGreater(ranking["best_overlap_pct"], 80.0)
        self.assertEqual(len(ranking["resume_matches"]), 2)

    def test_rank_resumes_for_job_no_resumes_configured(self):
        ranking = rank_resumes_for_job(
            {"title": "AI Engineer", "description": "Python"},
            resumes_override={},
        )
        self.assertIsNone(ranking["best_matching_resume_path"])
        self.assertEqual(ranking["best_overlap_pct"], 0.0)
        self.assertEqual(ranking["resume_matches"], [])

    def test_tag_best_matching_resume_and_score_job_dict(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ai_cv = os.path.join(tmpdir, "ai_resume.txt")
            da_cv = os.path.join(tmpdir, "da_resume.txt")
            with open(ai_cv, "w", encoding="utf-8") as f:
                f.write("SKILLS\nPython, PyTorch, LLM, RAG, LangChain, FastAPI\n")
            with open(da_cv, "w", encoding="utf-8") as f:
                f.write("SKILLS\nSQL, Power BI, DAX, Excel, Tableau\n")

            config = {
                "ROLES": [
                    {
                        "title": "AI Engineer",
                        "terms": ["ai engineer"],
                        "resume_path": ai_cv,
                        "years_experience": 1,
                    },
                    {
                        "title": "Data Analyst",
                        "terms": ["data analyst"],
                        "resume_path": da_cv,
                        "years_experience": 1,
                    },
                ],
                "TARGET_LOCATIONS": ["egypt", "cairo", "remote"],
                "TARGET_LEVELS": ["junior", "entry"],
                "FAVORITE_COMPANIES": [],
                "EXCLUDE_KEYWORDS": [],
            }
            job = {
                "title": "AI Engineer",
                "company": "Acme",
                "location": "Cairo, Egypt",
                "description": "Build LLM and RAG pipelines in Python with FastAPI and PyTorch.",
            }
            with patch("core.role_keywords.extract_keywords_with_gemini", return_value=[]):
                scored = score_job_dict(job, config=config)

            self.assertEqual(scored["best_matching_resume_path"], os.path.abspath(ai_cv))
            self.assertGreater(scored["resume_match_score"], 50.0)
            self.assertIn("python", scored["resume_match_details"]["matched_keywords"])

    def test_get_resumes_by_role_and_vocabularies_from_smart_screening_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cv_path = os.path.join(tmpdir, "cv_instructor.txt")
            with open(cv_path, "w", encoding="utf-8") as f:
                f.write("SKILLS\nPython, Teaching, Mentoring, Scratch, Robotics\n")

            profile = {
                "smart_screening": {
                    "resumes_by_role": {
                        "Programming Instructor": cv_path,
                    }
                }
            }
            config = {"ROLES": []}
            resumes = get_resumes_by_role(config=config, profile=profile)
            self.assertEqual(resumes["Programming Instructor"], os.path.abspath(cv_path))

            with patch("core.role_keywords.extract_keywords_with_gemini", return_value=[]):
                vocabs = get_resume_keyword_vocabularies(config=config, profile=profile)
            abs_cv = os.path.abspath(cv_path)
            self.assertIn(abs_cv, vocabs)
            self.assertIn("python", vocabs[abs_cv]["keywords"])
            self.assertIn(ontology.get_canonical_skill("robotics"), vocabs[abs_cv]["keywords"])

            job = {"title": "Robotics Instructor", "description": "Teach Python and Robotics."}
            tagged = tag_best_matching_resume(job, config=config, profile=profile)
            self.assertEqual(tagged["best_matching_resume_path"], abs_cv)

    def test_get_resumes_by_role_loads_profile_without_explicit_profile_arg(self):
        """
        Verifies get_resumes_by_role loads smart_screening.resumes_by_role
        via load_profile() when profile=None but config is provided (config != None).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            cv_path = os.path.join(tmpdir, "cv_instructor.txt")
            with open(cv_path, "w", encoding="utf-8") as f:
                f.write("SKILLS\nPython, Teaching, Mentoring, Scratch, Robotics\n")

            mock_profile = {
                "smart_screening": {
                    "resumes_by_role": {
                        "Programming Instructor": cv_path,
                    }
                }
            }
            config = {"ROLES": []}
            with patch("core.applicant_profile.load_profile", return_value=mock_profile):
                resumes = get_resumes_by_role(config=config, profile=None)
            self.assertEqual(resumes["Programming Instructor"], os.path.abspath(cv_path))

    def test_get_resume_keyword_vocabularies_loads_profile_without_explicit_profile_arg(self):
        """
        Verifies get_resume_keyword_vocabularies loads smart_screening.resumes_by_role
        via load_profile() when profile=None but config is provided (config != None).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            cv_path = os.path.join(tmpdir, "cv_instructor.txt")
            with open(cv_path, "w", encoding="utf-8") as f:
                f.write("SKILLS\nPython, Teaching, Mentoring, Scratch, Robotics\n")

            mock_profile = {
                "smart_screening": {
                    "resumes_by_role": {
                        "Programming Instructor": cv_path,
                    }
                }
            }
            config = {"ROLES": []}
            with patch("core.applicant_profile.load_profile", return_value=mock_profile):
                with patch("core.role_keywords.extract_keywords_with_gemini", return_value=[]):
                    vocabs = get_resume_keyword_vocabularies(config=config, profile=None)
            abs_cv = os.path.abspath(cv_path)
            self.assertIn(abs_cv, vocabs)
            self.assertIn("python", vocabs[abs_cv]["keywords"])
            self.assertIn(ontology.get_canonical_skill("robotics"), vocabs[abs_cv]["keywords"])

    def test_rank_resumes_for_job_loads_profile_without_explicit_profile_arg(self):
        """
        Verifies rank_resumes_for_job (via tag_best_matching_resume) loads
        smart_screening.resumes_by_role via load_profile() when profile=None but config is provided.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            cv_path = os.path.join(tmpdir, "cv_instructor.txt")
            with open(cv_path, "w", encoding="utf-8") as f:
                f.write("SKILLS\nPython, Teaching, Mentoring, Scratch, Robotics\n")

            mock_profile = {
                "smart_screening": {
                    "resumes_by_role": {
                        "Programming Instructor": cv_path,
                    }
                }
            }
            config = {"ROLES": []}
            job = {"title": "Robotics Instructor", "description": "Teach Python and Robotics."}
            with patch("core.applicant_profile.load_profile", return_value=mock_profile):
                with patch("core.role_keywords.extract_keywords_with_gemini", return_value=[]):
                    tagged = tag_best_matching_resume(job, config=config, profile=None)
            self.assertEqual(tagged["best_matching_resume_path"], os.path.abspath(cv_path))


if __name__ == "__main__":
    unittest.main()
