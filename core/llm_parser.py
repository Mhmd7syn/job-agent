import os
import json
import time
import logging
from dotenv import load_dotenv
from pydantic import BaseModel, Field
import datetime
from bs4 import BeautifulSoup

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # Project root
env_path = os.path.join(BASE_DIR, '.env')
load_dotenv(dotenv_path=env_path)

from core.gemini_client import get_gemini_client, generate_content_resilient

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

client = get_gemini_client()

class PostExtractionSchema(BaseModel):
    is_job: bool
    title: str = Field(default="Not specified")
    company: str = Field(default="Not specified")
    location: str = Field(default="Not specified")
    job_type: str = Field(default="Not specified", description="The job type (e.g., Full-time, Part-time, Internship).")
    description: str = Field(default="", description="VERBATIM full post text including ALL 'How to Apply' details, emails, phone numbers, URLs, and subject hints. NEVER summarize, paraphrase, or omit any application details.")
    job_url: str = Field(default="", description="The Post URL provided at the top of the post. Do NOT use application links found inside the post.")
    date_posted: str = Field(default="", description="The date the job was posted in YYYY-MM-DD format. Calculate using today's date if relative (e.g., '3 weeks ago' or 'منذ 3 أسابيع' -> subtract 21 days from today; '2 days ago' or 'منذ يومين' -> subtract 2 days; 'yesterday' or 'أمس' -> subtract 1 day).")

class MultiplePostsExtractionSchema(BaseModel):
    jobs: list[PostExtractionSchema]


class JobPageExtractionSchema(BaseModel):
    title: str = Field(default="Unknown")
    company: str = Field(default="Unknown")
    location: str = Field(default="Unknown")
    job_type: str = Field(default="Not specified", description="The job type (e.g., Full-time, Part-time, Internship).")
    date_posted: str = Field(default="", description="The date the job was posted in YYYY-MM-DD format. Calculate using today's date if relative (e.g., '3 weeks ago' or 'منذ 3 أسابيع' -> subtract 21 days from today; '2 days ago' or 'منذ يومين' -> subtract 2 days; 'yesterday' or 'أمس' -> subtract 1 day).")


def extract_json_ld(html_content: str) -> dict | None:
    """Zero-token Schema.org JSON-LD extractor.

    Searches for a <script type="application/ld+json"> tag containing a
    Schema.org JobPosting object and maps its fields to our internal schema.
    Returns a dict on success, or None to signal Gemini fallback is needed.
    """
    try:
        from scrapers.common import extract_json_ld_job
        res = extract_json_ld_job(html_content)
        title = res.get('title')
        if title:
            date_posted = res.get('date_posted', '')
            if date_posted and 'T' in date_posted:
                date_posted = date_posted.split('T')[0]
            logging.debug(f"    ⚡ JSON-LD hit: '{title}' @ '{res.get('company', 'Unknown')}' (zero tokens)")
            return {
                'title': title,
                'company': res.get('company') or 'Unknown',
                'location': res.get('location') or 'Unknown',
                'job_type': res.get('job_type') or 'Not specified',
                'description': res.get('description') or '',
                'date_posted': date_posted,
            }
    except Exception as e:
        logging.debug(f"JSON-LD extraction error (non-fatal): {e}")
    return None


def extract_feed_posts_with_ai(feed_text):
    prompt = f"""
    You are an expert HR assistant. Read the following text from a LinkedIn search feed or job card and extract all the job listings you can find in it.
    For each job, extract the title, company, location, the description, and the job_url (Post URL).
    CRITICAL ON DESCRIPTION: You MUST copy the post description text VERBATIM from the feed text. Do NOT summarize or paraphrase it. You MUST preserve all 'How to Apply' details, emails, phone numbers, URLs, and subject hints.
    CRITICAL ON JOB URL: For job_url, you MUST extract the 'Post URL' or Job Link provided at the beginning of each block. Do NOT extract links from within the post text (like application links).
    CRITICAL ON COMPANY NAME: If the company field in the posting header is listed as 'Confidential', 'Unknown', or is missing, inspect the job description text for mentions of the hiring company (e.g., 'Advansys is looking for...', 'About [Company]', or 'We at [Company] are seeking...'). If a specific company name is revealed in the description text, extract that real company name instead of 'Confidential'.
    Ignore generic posts, articles, and people looking for jobs.
    Today's date is {datetime.date.today().isoformat()}. Use it to calculate YYYY-MM-DD from English or Arabic relative times (e.g. '1w', '2d', '1 week ago', 'منذ 3 أسابيع', 'قبل يومين', 'أمس').

    Feed Text:
    {feed_text}
    """
    
    if not client:
        return {"error": "No Gemini API Key"}
        
    try:
        response, _ = generate_content_resilient(
            client=client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=MultiplePostsExtractionSchema,
            ) if types else None,
            preferred_model="gemini-flash-lite-latest",
        )
        return json.loads(response.text)
    except Exception as e:
        return {"error": str(e)}

def extract_job_page_with_ai(page_text):
    prompt = f"""
    You are an expert HR assistant. Read the following raw text extracted from a job board webpage and extract the structured job details: title, company, location, job_type, and date_posted.
    CRITICAL: This tool only extracts the structured fields listed above. Do NOT generate, rewrite, or return a job description.
    CRITICAL ON COMPANY NAME: If the company field is listed as 'Confidential', 'Unknown', or is missing, inspect the body text for mentions of the hiring company (e.g., 'Advansys is looking for...', 'About [Company]', or 'We at [Company] are seeking...'). If a specific company name is revealed in the description, extract that real company name instead of 'Confidential'.
    Ignore navigation menus, footers, and generic UI text. Focus on the actual job posting.
    Today's date is {datetime.date.today().isoformat()}. Use it to calculate YYYY-MM-DD from English or Arabic relative times (e.g. '1w', '2d', '1 week ago', 'منذ 3 أسابيع', 'قبل يومين', 'أمس').

    Webpage Text:
    {page_text}
    """
    
    if not client:
        return {"error": "No Gemini API Key"}
        
    try:
        response, _ = generate_content_resilient(
            client=client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=JobPageExtractionSchema,
            ) if types else None,
            preferred_model="gemini-flash-lite-latest",
        )
        return json.loads(response.text)
    except Exception as e:
        return {"error": str(e)}

def evaluate_run_with_ai(logs_text, csv_text, user_brief=""):
    prompt = f"""
    You are an expert AI assistant evaluating a job scraping script run.
    The user wants you to evaluate the project's performance and check for any enhancements.
    
    User Profile & Preferences:
    {user_brief if user_brief else "No specific preferences provided."}
    
    Execution Logs:
    {logs_text}
    
    Found Jobs (CSV Preview):
    {csv_text}
    
    Please provide a brief evaluation of the run, noting any errors in the logs, the quality/quantity of jobs found based on the User Profile & Preferences, and suggest potential enhancements. Keep it concise and helpful.
    """
    
    if not client:
        return "No Gemini API Key found. Cannot evaluate."
        
    try:
        response, _ = generate_content_resilient(
            client=client,
            contents=prompt,
            preferred_model="gemini-flash-lite-latest",
        )
        if response and response.text:
            return response.text
    except Exception as e:
        return f"Error during AI evaluation: {e}"
        
    return "Error during AI evaluation: Exceeded retries"

