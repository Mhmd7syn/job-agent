import copy
import json
import unittest
from pathlib import Path

from core.scorer import calculate_score, compile_scorer_meta, extract_experience_years, is_valid_job
from core.skill_ontology import ontology
from core.text_normalizer import get_word_pattern, normalize_phrase

GOLD_DIR = Path(__file__).parent / "data" / "gold_standard"
MANIFEST_PATH = GOLD_DIR / "fixtures_manifest.json"

GOLD_CONFIG = {
    "ROLES": [
        {
            "title": "Computer Vision & AI",
            "english_terms": [
                "Computer Vision Engineer",
                "AI Engineer",
                "Backend / Cloud Engineer",
                "Backend Engineer",
            ],
            "years_experience": 1,
            "resume_keywords": [
                "python", "pytorch", "opencv", "yolo", "cuda", "docker",
                "langgraph", "rag", "fastapi", "gcp", "k8s", "rest api", "postgresql",
            ],
        },
        {
            "title": "Data Analytics & BI",
            "english_terms": ["Data Analyst", "BI Analyst"],
            "years_experience": 1,
            "resume_keywords": ["sql", "power bi", "dax", "star schema", "etl", "python", "excel"],
        },
        {
            "title": "Data Science & Machine Learning",
            "english_terms": ["Data Scientist", "Machine Learning Engineer", "ML / Data Engineer"],
            "years_experience": 1,
            "resume_keywords": [
                "python", "pandas", "sql", "scikit-learn", "xgboost",
                "statistics", "pytorch", "docker", "pipeline", "database",
            ],
        },
        {
            "title": "Teaching & STEM Instructor",
            "english_terms": ["Programming & Robotics Instructor", "Programming Instructor", "Robotics Instructor"],
            "years_experience": 1,
            "resume_keywords": ["python", "c++", "scratch", "arduino", "curriculum design", "teaching", "mentoring"],
        },
    ],
    "TARGET_LOCATIONS": ["Cairo", "Giza", "Remote", "Global"],
    "TARGET_LEVELS": ["Intern / Student", "Fresh Graduate / Entry-level", "Junior"],
    "LEVEL_EXCLUDE": ["Mid-Level", "Senior / Lead", "Manager / Director"],
    "EXCLUDE_KEYWORDS": ["sales", "hr", "human resources", "cold calling"],
    "RESTRICTED_REMOTE_KEYWORDS": ["us only", "uk only", "eu only", "united states"],
    "FAVORITE_COMPANIES": ["cairoai"],
    "EXCLUDED_COMPANIES": [],
}


def _skill_in_text(skill: str, text_lower: str, text_norm: str) -> bool:
    for _, pat in ontology.get_synonym_pattern_pairs(skill):
        if pat.search(text_lower):
            return True
    for _, pat in ontology.get_lemma_pattern_pairs(skill):
        if pat.search(text_norm):
            return True
    return get_word_pattern(skill.lower()).search(text_lower) is not None


class TestGoldScoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.compiled_config = copy.deepcopy(GOLD_CONFIG)
        cls.compiled_config["_compiled_meta"] = compile_scorer_meta(cls.compiled_config)

    def test_ontology_synonym_and_inflection_normalization(self):
        synonym_pairs = [
            ("gcp", "google cloud platform"),
            ("k8s", "kubernetes"),
            ("restful api", "rest api"),
            ("postgresql", "sql"),
            ("yolov8", "yolo"),
            ("sklearn", "scikit-learn"),
            ("star-schema", "star schema"),
        ]
        for left, right in synonym_pairs:
            with self.subTest(left=left, right=right):
                self.assertTrue(ontology.are_synonyms(left, right))
                self.assertEqual(ontology.get_canonical_skill(left), ontology.get_canonical_skill(right))

        jd_14_text = (GOLD_DIR / "job_descriptions/jd_14_inflection_mlops.txt").read_text(encoding="utf-8")
        normalized = normalize_phrase(jd_14_text)
        self.assertIn("develop", normalized)
        self.assertIn("pipeline", normalized)
        self.assertIn("database", normalized)
        self.assertIn("train", normalized)

    def test_resume_ground_truth_skills_present_and_normalized(self):
        for entry in self.manifest["resumes"]:
            with self.subTest(resume=entry["id"]):
                text = (GOLD_DIR / entry["file"]).read_text(encoding="utf-8")
                text_lower = text.lower()
                text_norm = normalize_phrase(text)
                skills = entry["expected_canonical_skills"]
                self.assertEqual(ontology.deduplicate_skills(skills + skills), skills)
                for skill in skills:
                    self.assertTrue(
                        _skill_in_text(skill, text_lower, text_norm),
                        f"Expected skill '{skill}' not matched in {entry['id']}",
                    )

    def test_all_gold_jds_deterministic_scoring_and_compiled_parity(self):
        jds = self.manifest["job_descriptions"]
        self.assertGreaterEqual(len(jds), 15)

        scores_by_id = {}
        for entry in jds:
            with self.subTest(jd=entry["id"]):
                text = (GOLD_DIR / entry["file"]).read_text(encoding="utf-8")
                row = {
                    "title": entry["title"],
                    "description": text,
                    "location": entry["location"],
                    "company": "TestCo",
                }
                s1 = calculate_score(row, config=GOLD_CONFIG, apply_date_penalty=False)
                s2 = calculate_score(row, config=GOLD_CONFIG, apply_date_penalty=False)
                s_compiled = calculate_score(row, config=self.compiled_config, apply_date_penalty=False)

                self.assertIsInstance(s1, int)
                self.assertEqual(s1, s2)
                self.assertEqual(s1, s_compiled)
                self.assertEqual(is_valid_job(row, config=GOLD_CONFIG), s1 > 0)

                if entry["expected_seniority_excluded"] or entry["expected_non_tech"]:
                    self.assertEqual(s1, 0)
                elif entry["category"] != "arabic_only":
                    self.assertGreater(s1, 0)

                scores_by_id[entry["id"]] = s1

        self.assertGreater(scores_by_id["jd_01"], scores_by_id["jd_11"])
        self.assertGreater(scores_by_id["jd_01"], scores_by_id["jd_12"])

    def test_seniority_non_tech_and_experience_gap_penalties(self):
        jd_12_text = (GOLD_DIR / "job_descriptions/jd_12_non_tech_disqualified.txt").read_text(encoding="utf-8")
        non_tech_no_senior = {
            "title": "HR & Sales Coordinator",
            "description": jd_12_text,
            "location": "Cairo",
            "company": "TestCo",
        }
        self.assertEqual(calculate_score(non_tech_no_senior, config=GOLD_CONFIG, apply_date_penalty=False), 0)

        jd_01_text = (GOLD_DIR / "job_descriptions/jd_01_cv_engineer_en.txt").read_text(encoding="utf-8")
        no_exp_desc = jd_01_text.replace("1-2 years experience with ", "")
        base_row = {"title": "Junior Computer Vision Engineer", "description": no_exp_desc, "location": "Cairo", "company": "TestCo"}
        exp_row = {**base_row, "description": no_exp_desc + "\nRequirements: 3+ years of experience in computer vision."}
        degree_months_row = {**base_row, "description": no_exp_desc + "\nBachelor degree (4 years). 6 months internship."}

        base_score = calculate_score(base_row, config=GOLD_CONFIG, apply_date_penalty=False)
        exp_score = calculate_score(exp_row, config=GOLD_CONFIG, apply_date_penalty=False)
        degree_score = calculate_score(degree_months_row, config=GOLD_CONFIG, apply_date_penalty=False)

        self.assertEqual(extract_experience_years(exp_row["description"]), 3)
        self.assertIsNone(extract_experience_years(degree_months_row["description"]))
        self.assertEqual(base_score - exp_score, 10)
        self.assertEqual(degree_score, base_score)

    def test_cluster_score_prevents_single_domain_stuffing(self):
        vision_only = ["computer vision", "opencv", "yolo", "object detection", "image segmentation", "image processing"]
        vision_score, _ = ontology.calculate_cluster_score(vision_only, base_points_per_skill=3, max_cluster_points=12)
        self.assertEqual(vision_score, 12)

        cross_domain = ["pytorch", "opencv", "docker", "gcp", "sql", "fastapi"]
        cross_score, _ = ontology.calculate_cluster_score(cross_domain, base_points_per_skill=3, max_cluster_points=12)
        self.assertGreater(cross_score, vision_score)


if __name__ == "__main__":
    unittest.main()
