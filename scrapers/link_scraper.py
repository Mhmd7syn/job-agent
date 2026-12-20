import os
import sys
import re
import json
import logging
import datetime
import urllib.parse
from bs4 import BeautifulSoup

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from core.llm_parser import extract_json_ld, extract_job_page_with_ai, extract_feed_posts_with_ai
from core.scorer import load_latest_config
from scrapers.common import (
    resolve_canonical_apply_url,
    extract_embedded_apply_url,
    is_valid_specific_apply_url,
    extract_json_ld_job,
    html_to_text,
)

# Setup logger
logger = logging.getLogger("link_scraper")


def _normalize_url(url: str) -> str:
    """Cleans and ensures scheme on URL."""
    url = (url or "").strip()
    if not url:
        return ""
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "https://" + url
    return url


def detect_scraper_type(url: str) -> str:
    """Infers the appropriate scraper type from a URL string."""
    url_lower = (url or "").lower()
    if "linkedin.com" in url_lower or "eg.linkedin.com" in url_lower:
        if any(p in url_lower for p in ["/posts/", "/feed/update/", "activity", "ugcpost", "share:"]):
            return "linkedin_post"
        return "linkedin_job"
    elif "wuzzuf.net" in url_lower:
        return "wuzzuf"
    elif "tanqeeb.com" in url_lower:
        return "tanqeeb"
    elif "bayt.com" in url_lower:
        return "bayt"
    elif "glassdoor.com" in url_lower:
        return "glassdoor"
    elif "indeed.com" in url_lower:
        return "indeed"
    else:
        return "generic"


from core.job_utils import (
    make_job_id as _make_job_id,
    normalize_job_type as _fix_job_type,
    parse_job_date as _parse_relative_date,
    extract_location_and_setup,
    normalize_job_dict,
    score_job_dict,
)


# ---------------------------------------------------------------------------
# Individual Platform Scrapers
# ---------------------------------------------------------------------------

def _scrape_linkedin_job(url: str) -> dict:
    """Scrapes a LinkedIn job view link via public Guest API with DOM/JSON-LD parsing."""
    from curl_cffi import requests as c_requests
    
    clean_url = url.split("?")[0]
    m_id = re.search(r'(?:currentJobId=|/jobs/view/|/jobs/view/\D*?)(\d{8,12})', url)
    job_id_num = m_id.group(1) if m_id else None
    guest_res = None

    # 1. Try public guest API detail endpoint
    if job_id_num:
        detail_url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id_num}"
        try:
            r = c_requests.get(detail_url, impersonate="chrome120", timeout=10)
            if r.status_code == 200 and r.text:
                soup = BeautifulSoup(r.text, "html.parser")
                title_elem = soup.find("h2", class_=lambda c: c and "top-card-layout__title" in c) or soup.find("h1")
                comp_elem = soup.find("a", class_=lambda c: c and "topcard__org-name-link" in c) or soup.find("span", class_=lambda c: c and "topcard__flavor" in c)
                loc_elem = soup.find("span", class_=lambda c: c and "topcard__flavor--bullet" in c)
                desc_elem = soup.find("div", class_="show-more-less-html__markup") or soup.find("div", class_=lambda c: c and "description" in c)
                time_tag = soup.find("span", class_=lambda c: c and "posted-time-ago__text" in c) or soup.find("time")

                # Extract criteria (Seniority, Employment type, etc.)
                criteria_items = []
                for item in soup.find_all("li", class_=lambda c: c and "description__job-criteria-item" in c):
                    criteria_items.append(item.get_text(separator=": ", strip=True))
                criteria_text = "\n".join(criteria_items)

                title = title_elem.text.strip() if title_elem else ""
                company = comp_elem.text.strip() if comp_elem else "Unknown"
                loc_val = loc_elem.text.strip() if loc_elem else "Not specified"
                from scrapers.common import html_to_text
                desc = html_to_text(str(desc_elem)) if desc_elem else ""
                date_str = time_tag.text.strip() if time_tag else ""

                if criteria_text and desc:
                    desc = f"{criteria_text}\n\n{desc}"

                emp_type = "Not specified"
                for crit in criteria_items:
                    if "employment type" in crit.lower():
                        emp_type = crit.split(":")[-1].strip()

                # Extract apply URL and easy apply from guest HTML if present
                apply_url = None
                is_ea = None
                apply_a = soup.find("a", class_=lambda c: c and "apply" in c) or soup.find("a", href=lambda h: h and ("/safety/go/" in h or "externalApply" in h))
                if apply_a and apply_a.get("href"):
                    raw_href = apply_a["href"]
                    apply_url = resolve_canonical_apply_url(raw_href)
                    is_ea = False
                apply_btn_soup = soup.find("button", class_=lambda c: c and "apply" in c)
                if apply_btn_soup:
                    btn_text = apply_btn_soup.get_text(separator=" ", strip=True).lower()
                    if "easy apply" in btn_text:
                        is_ea = True

                if not apply_url and not is_ea:
                    apply_url = extract_embedded_apply_url(html_content=r.text, text_content=desc)

                fixed_job_type = _fix_job_type(emp_type, title, desc)

                if title and len(title) > 2:
                    clean_l, extracted_setup = extract_location_and_setup(loc_val, title, desc)
                    guest_res = {
                        "title": title,
                        "company": company,
                        "location": clean_l or loc_val,
                        "job_type": fixed_job_type,
                        "description": desc,
                        "date_posted": _parse_relative_date(date_str),
                        "site": "linkedin",
                        "job_url": clean_url,
                        "apply_url": apply_url,
                        "is_easy_apply": is_ea
                    }
                    if extracted_setup in ("Hybrid", "Remote"):
                        guest_res["workplace_setup"] = extracted_setup
                        return guest_res
        except Exception as e:
            logger.debug(f"LinkedIn guest API fetch failed: {e}")

    # 2. Enrich or fallback via Playwright persistent session
    try:
        from scrapers.playwright_scraper import LinkedInSession
        with LinkedInSession() as page:
            if page:
                for nav_attempt in range(2):
                    try:
                        page.goto(clean_url, wait_until="domcontentloaded", timeout=15000)
                        page.wait_for_timeout(1500)
                        break
                    except Exception as pe:
                        if nav_attempt == 0:
                            page.wait_for_timeout(2000)
                        else:
                            raise pe

                # Click see more if present
                try:
                    see_more = page.query_selector('.show-more-less-html__button, button[aria-label*="more" i]')
                    if see_more:
                        see_more.click()
                except Exception:
                    pass

                pw_extracted = page.evaluate("""() => {
                    const main = document.querySelector('main') || document.body;

                    // Setup detection
                    let setup = null;
                    const chips = Array.from(main.querySelectorAll('span, button, div, a, li')).filter(el => {
                        const txt = (el.innerText || '').trim();
                        return el.children.length === 0 && /^(?:Hybrid|Remote|On-site|Onsite|حضوري|هجين|عن بعد)$/i.test(txt);
                    });
                    for (const chip of chips) {
                        const t = chip.innerText.trim();
                        if (/hybrid|هجين/i.test(t)) { setup = 'Hybrid'; break; }
                        if (/remote|عن بعد/i.test(t)) { setup = 'Remote'; break; }
                        if (/on-?site|حضوري/i.test(t)) { setup = 'On-site'; break; }
                    }
                    if (!setup) {
                        const topText = (main.innerText || '').slice(0, 1500);
                        const m = topText.match(/\\b(Hybrid|Remote|On-site|Onsite)\\b/i);
                        if (m) {
                            const val = m[1].toLowerCase();
                            if (val === 'hybrid') setup = 'Hybrid';
                            else if (val === 'remote') setup = 'Remote';
                            else if (val.includes('site')) setup = 'On-site';
                        }
                    }

                    // Title
                    let title = document.querySelector('h1, .jobs-unified-top-card__job-title, .top-card-layout__title')?.innerText.trim() || '';
                    if (!title) {
                        const docTitle = document.title || '';
                        if (docTitle.includes('|')) {
                            const cand = docTitle.split('|')[0].trim();
                            if (cand && !/^(LinkedIn|Jobs|Feed)/i.test(cand)) title = cand;
                        }
                    }

                    // Company
                    let comp = document.querySelector('.jobs-unified-top-card__company-name, .topcard__org-name-link, .job-details-jobs-unified-top-card__company-name, a[href*="/company/"]')?.innerText.trim() || '';
                    if (!comp) {
                        const docTitle = document.title || '';
                        const parts = docTitle.split('|').map(s => s.trim());
                        if (parts.length >= 2 && !/linkedin/i.test(parts[1])) comp = parts[1];
                    }

                    // Location
                    const locEls = Array.from(main.querySelectorAll('span, div, li')).filter(el => {
                        const t = (el.innerText || '').trim();
                        return el.children.length === 0 && /(?:Cairo|Egypt|Giza|Alexandria|Remote)/i.test(t);
                    });
                    let loc = locEls.length > 0 ? locEls[0].innerText.trim() : (document.querySelector('.jobs-unified-top-card__bullet, .topcard__flavor--bullet')?.innerText.trim() || '');

                    // Description
                    const desc = document.querySelector('.jobs-description__content, .show-more-less-html__markup, #job-details')?.innerHTML || '';

                    // Apply info
                    let applyHref = null;
                    let isEasy = null;
                    let applyAnchor = document.querySelector('a.jobs-apply-button, a[href*="/safety/go/"], a[aria-label*="Apply to"], a.apply-button');
                    if (applyAnchor && applyAnchor.href) {
                        applyHref = applyAnchor.href;
                        isEasy = false;
                    }
                    let applyBtn = document.querySelector('button.jobs-apply-button, button[class*="apply"]');
                    if (applyBtn) {
                        let text = applyBtn.innerText.trim().toLowerCase();
                        let dataUrl = applyBtn.getAttribute('data-apply-url');
                        applyHref = applyHref || dataUrl;
                        isEasy = text.includes('easy apply');
                    }

                    return {
                        title,
                        company: comp,
                        location: loc,
                        description: desc,
                        setup,
                        applyHref,
                        isEasy
                    };
                }""")

                # Resolve apply url
                apply_url = None
                raw_pw_href = pw_extracted.get("applyHref")
                if raw_pw_href:
                    apply_url = resolve_canonical_apply_url(raw_pw_href)

                pw_setup = pw_extracted.get("setup")
                pw_is_easy = pw_extracted.get("isEasy")

                if not apply_url and not pw_is_easy:
                    pw_desc = html_to_text(pw_extracted.get("description") or "")
                    apply_url = extract_embedded_apply_url(
                        html_content=pw_extracted.get("description") or "",
                        text_content=pw_desc
                    )

                if guest_res:
                    if pw_setup:
                        guest_res["workplace_setup"] = pw_setup
                    if apply_url and not guest_res.get("apply_url"):
                        guest_res["apply_url"] = apply_url
                    if pw_is_easy is not None and guest_res.get("is_easy_apply") is None:
                        guest_res["is_easy_apply"] = pw_is_easy
                    if pw_extracted.get("location"):
                        clean_loc, _ = extract_location_and_setup(pw_extracted["location"])
                        if clean_loc:
                            guest_res["location"] = clean_loc
                    return guest_res

                title = pw_extracted.get("title")
                if title:
                    comp = pw_extracted.get("company") or "Unknown"
                    pw_loc = pw_extracted.get("location") or "Not specified"
                    from scrapers.common import html_to_text, filter_linkedin_social_noise
                    pw_desc = filter_linkedin_social_noise(html_to_text(pw_extracted.get("description") or ""))
                    clean_loc, extracted_setup = extract_location_and_setup(pw_loc, title, pw_desc)
                    return {
                        "title": title,
                        "company": comp,
                        "location": clean_loc or pw_loc,
                        "job_type": _fix_job_type("", title, pw_desc),
                        "description": pw_desc,
                        "date_posted": datetime.date.today().isoformat(),
                        "site": "linkedin",
                        "job_url": clean_url,
                        "apply_url": apply_url,
                        "is_easy_apply": pw_is_easy,
                        "workplace_setup": pw_setup or extracted_setup or "On-site"
                    }
    except Exception as e:
        logger.warning(f"Playwright fallback for LinkedIn job failed: {e}")

    return guest_res or {}


def _extract_linkedin_post_date(url: str) -> str:
    """Extracts date from LinkedIn post ID if present in URL."""
    try:
        m = re.search(r'(?:share|activity|ugcPost)[:\-](\d{18,20})', url)
        if m:
            ts = (int(m.group(1)) >> 22) / 1000.0
            return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d')
    except Exception:
        pass
    return ""


def _scrape_linkedin_post(url: str, raw_text: str = "") -> dict:
    """Scrapes a LinkedIn post or hiring feed update using Playwright and AI extraction."""
    post_text = (raw_text or "").strip()

    # Try fast HTTP request with curl_cffi first for og:description
    if not post_text or len(post_text) < 100:
        try:
            from curl_cffi import requests as c_requests
            r = c_requests.get(url, impersonate="chrome120", timeout=8)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                meta = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
                if meta and meta.get("content") and len(meta["content"]) > 40:
                    post_text = meta["content"]
        except Exception:
            pass

    # Fall back to Playwright if still no post_text or too short
    if not post_text or len(post_text) < 100:
        try:
            from scrapers.playwright_scraper import LinkedInSession
            with LinkedInSession() as page:
                if page:
                    page.goto(url, wait_until="domcontentloaded", timeout=18000)
                    page.wait_for_timeout(1500)
                    # Expand any "see more" buttons on the post
                    page.evaluate("""() => {
                        document.querySelectorAll('.feed-shared-inline-show-more-text__see-more-less-toggle, button.see-more, button[aria-label*="more" i]').forEach(b => b.click());
                    }""")
                    page.wait_for_timeout(500)

                    post_text = page.evaluate("""() => {
                        let article = document.querySelector('.feed-shared-update-v2, article, main');
                        return article ? article.innerText : document.body.innerText;
                    }""")
        except Exception as e:
            logger.warning(f"Playwright error loading LinkedIn post: {e}")

    if not post_text:
        raise ValueError("Could not extract post content from LinkedIn. Please ensure the link is accessible or paste the post text.")

    from scrapers.common import filter_linkedin_social_noise
    post_text = filter_linkedin_social_noise(post_text)

    # Extract any embedded apply link (e.g. ATS, Google Forms, unshortened lnkd.in/bit.ly)
    apply_url = extract_embedded_apply_url(text_content=post_text)

    # Process post text with Gemini AI
    ai_data = extract_feed_posts_with_ai(f"Post URL: {url}\n\n{post_text[:12000]}")
    if ai_data and not ai_data.get("error"):
        jobs = ai_data.get("jobs", [])
        if jobs:
            j = jobs[0]
            title = j.get("title", "Unknown")
            company = j.get("company", "Unknown")
            loc_val = j.get("location", "Not specified")
            desc = post_text
            job_type = j.get("job_type", "Not specified")
            date_posted = j.get("date_posted") or _extract_linkedin_post_date(url) or datetime.date.today().isoformat()

            return {
                "title": title,
                "company": company,
                "location": loc_val,
                "job_type": _fix_job_type(job_type, title, desc),
                "description": desc,
                "date_posted": _parse_relative_date(date_posted),
                "site": "linkedin_posts",
                "job_url": url,
                "apply_url": apply_url or None
            }

    # Fallback to general job page AI extraction
    ai_page = extract_job_page_with_ai(post_text[:10000])
    if ai_page and not ai_page.get("error"):
        return {
            "title": ai_page.get("title", "Job Posting"),
            "company": ai_page.get("company", "Unknown"),
            "location": ai_page.get("location", "Not specified"),
            "job_type": _fix_job_type(ai_page.get("job_type", "Not specified")),
            "description": post_text,
            "date_posted": _parse_relative_date(ai_page.get("date_posted") or _extract_linkedin_post_date(url)),
            "site": "linkedin_posts",
            "job_url": url,
            "apply_url": apply_url or None
        }

    return {
        "title": "LinkedIn Job Post",
        "company": "Unknown",
        "location": "Not specified",
        "job_type": "Not specified",
        "description": post_text[:2000],
        "date_posted": _extract_linkedin_post_date(url) or datetime.date.today().isoformat(),
        "site": "linkedin_posts",
        "job_url": url,
        "apply_url": apply_url or None
    }


def _scrape_wuzzuf(url: str) -> dict:
    """Scrapes a Wuzzuf job posting page."""
    from curl_cffi import requests as c_requests
    
    r = c_requests.get(url, impersonate="chrome120", timeout=10)
    if r.status_code != 200:
        raise ValueError(f"Wuzzuf returned status code {r.status_code}")

    soup = BeautifulSoup(r.text, "html.parser")
    json_ld = extract_json_ld_job(r.text)
    apply_url = json_ld.get("apply_url")
    is_ea = json_ld.get("is_easy_apply")
    if apply_url:
        apply_url = resolve_canonical_apply_url(apply_url)

    title_elem = soup.find("h1")
    title = title_elem.text.strip() if title_elem else (json_ld.get("title") or "")

    # Company
    comp_elem = soup.find("a", href=lambda h: h and ("/jobs/careers/" in h or "/company/" in h)) or soup.find("a", class_=lambda c: c and "css-1557q9l" in c)
    company = comp_elem.text.strip() if comp_elem else (json_ld.get("company") or "")

    # Location
    loc_elem = soup.find("span", class_=lambda c: c and "css-97682w" in c) or soup.find("strong", class_=lambda c: c and "location" in str(c).lower())
    loc_val = loc_elem.text.strip() if loc_elem else (json_ld.get("location") or "Egypt")

    # Description and body text
    for s in soup(["script", "style", "nav", "header", "footer"]):
        s.decompose()
    clean_text = soup.get_text(separator="\n", strip=True)

    # Detect embedded ATS or external apply links in description or DOM
    embedded_apply = extract_embedded_apply_url(html_content=r.text, text_content=clean_text)
    if embedded_apply:
        apply_url = embedded_apply
        is_ea = False

    # If title or company missing, let AI extract from page
    if not title or not company:
        ai_res = extract_job_page_with_ai(clean_text[:8000])
        if ai_res and not ai_res.get("error"):
            title = title or ai_res.get("title", "Unknown")
            company = company or ai_res.get("company", "Unknown")
            loc_val = loc_val or ai_res.get("location", "Egypt")
            desc = clean_text
            return {
                "title": title,
                "company": company,
                "location": loc_val,
                "job_type": _fix_job_type(ai_res.get("job_type", "Full-time"), title, desc),
                "description": desc,
                "date_posted": _parse_relative_date(ai_res.get("date_posted")),
                "site": "wuzzuf",
                "job_url": url,
                "apply_url": apply_url or None,
                "is_easy_apply": is_ea
            }

    return {
        "title": title,
        "company": company or "Unknown",
        "location": loc_val or "Egypt",
        "job_type": _fix_job_type("Full-time", title, clean_text),
        "description": clean_text[:4000],
        "date_posted": datetime.date.today().isoformat(),
        "site": "wuzzuf",
        "job_url": url,
        "apply_url": apply_url or None,
        "is_easy_apply": is_ea
    }


def _scrape_tanqeeb(url: str) -> dict:
    """Scrapes a Tanqeeb job page. If apply_url is one of our scrapers, delegates to scrape_job_from_url."""
    from scrapers.tanqeeb_scraper import fetch_tanqeeb_job_details, get_scraped_site_from_url

    details = fetch_tanqeeb_job_details(url)
    apply_url = (details.get("apply_url") or "").strip()
    if apply_url:
        apply_url = resolve_canonical_apply_url(apply_url)

    if apply_url and get_scraped_site_from_url(apply_url):
        logger.info(f"Tanqeeb job points to {apply_url}. Scraping direct link...")
        try:
            job = scrape_job_from_url(apply_url)
            if job:
                if not job.get("apply_url"):
                    job["apply_url"] = apply_url
                return job
        except Exception as e:
            logger.warning(f"Direct scrape of apply_url {apply_url} failed: {e}. Falling back to Tanqeeb content.")

    final_url = url
    final_site = "tanqeeb"

    from curl_cffi import requests as c_requests
    
    r = c_requests.get(url, impersonate="chrome120", timeout=10)
    if r.status_code != 200 and not details.get("description"):
        raise ValueError(f"Tanqeeb returned status code {r.status_code}")

    title = ""
    company = details.get("company", "")
    desc = details.get("description", "")
    page_text = ""

    if r.status_code == 200:
        soup = BeautifulSoup(r.text, "html.parser")
        json_ld = extract_json_ld(r.text)
        if json_ld and json_ld.get("title"):
            json_ld["site"] = final_site
            json_ld["job_url"] = final_url
            if apply_url:
                json_ld["apply_url"] = apply_url
            return json_ld

        title_elem = soup.find("h1") or soup.find("h2")
        title = title_elem.text.strip() if title_elem else ""

        if not desc:
            desc_div = soup.find("div", class_=lambda c: c and any(k in str(c) for k in ["vacancy-desc", "job-description", "card-body", "details-content"]))
            desc = desc_div.get_text(separator="\n", strip=True) if desc_div else ""

        for s in soup(["script", "style", "nav", "header", "footer"]):
            s.decompose()
        page_text = soup.get_text(separator="\n", strip=True)

    if not apply_url or 'tanqeeb.com' in apply_url:
        embedded_apply = extract_embedded_apply_url(
            html_content=r.text if r.status_code == 200 else "",
            text_content=desc or page_text
        )
        if embedded_apply:
            apply_url = embedded_apply

    if not title or len(desc) < 40:
        ai_res = extract_job_page_with_ai((desc or page_text)[:8000]) if (desc or page_text) else {}
        if ai_res and not ai_res.get("error"):
            return {
                "title": ai_res.get("title", title or "Unknown"),
                "company": company or ai_res.get("company", "Unknown"),
                "location": ai_res.get("location", "Egypt"),
                "job_type": _fix_job_type(ai_res.get("job_type", "Full-time")),
                "description": desc or page_text,
                "date_posted": _parse_relative_date(ai_res.get("date_posted")),
                "site": final_site,
                "job_url": final_url,
                "apply_url": apply_url or None
            }

    return {
        "title": title or "Job Opportunity",
        "company": company or "Unknown",
        "location": "Egypt",
        "job_type": "Full-time",
        "description": desc or page_text[:4000],
        "date_posted": datetime.date.today().isoformat(),
        "site": final_site,
        "job_url": final_url,
        "apply_url": apply_url or None
    }


def _scrape_bayt(url: str) -> dict:
    """Scrapes a Bayt job posting page."""
    from curl_cffi import requests as c_requests
    
    r = c_requests.get(url, impersonate="chrome120", timeout=10)
    if r.status_code != 200:
        raise ValueError(f"Bayt returned status code {r.status_code}")

    json_ld = extract_json_ld_job(r.text)
    apply_url = json_ld.get("apply_url")
    is_ea = json_ld.get("is_easy_apply")
    if apply_url:
        apply_url = resolve_canonical_apply_url(apply_url)

    soup = BeautifulSoup(r.text, "html.parser")
    title_elem = soup.find("h1")
    title = title_elem.text.strip() if title_elem else (json_ld.get("title") or "")

    for s in soup(["script", "style", "nav", "header", "footer"]):
        s.decompose()
    clean_text = soup.get_text(separator="\n", strip=True)

    embedded_apply = extract_embedded_apply_url(html_content=r.text, text_content=clean_text)
    if embedded_apply:
        apply_url = embedded_apply
        is_ea = False

    if json_ld and json_ld.get("title") and json_ld.get("description"):
        return {
            "title": json_ld["title"],
            "company": json_ld.get("company") or "Unknown",
            "location": json_ld.get("location") or "Middle East",
            "job_type": _fix_job_type(json_ld.get("job_type", "Full-time")),
            "description": json_ld["description"],
            "date_posted": _parse_relative_date(json_ld.get("date_posted")),
            "site": "bayt",
            "job_url": url,
            "apply_url": apply_url or None,
            "is_easy_apply": is_ea
        }

    ai_res = extract_job_page_with_ai(clean_text[:8000])
    if ai_res and not ai_res.get("error"):
        return {
            "title": ai_res.get("title", title or "Unknown"),
            "company": ai_res.get("company", "Unknown"),
            "location": ai_res.get("location", "Middle East"),
            "job_type": _fix_job_type(ai_res.get("job_type", "Full-time")),
            "description": clean_text,
            "date_posted": _parse_relative_date(ai_res.get("date_posted")),
            "site": "bayt",
            "job_url": url,
            "apply_url": apply_url or None,
            "is_easy_apply": is_ea
        }

    return {
        "title": title or "Bayt Job",
        "company": json_ld.get("company") or "Unknown",
        "location": json_ld.get("location") or "Middle East",
        "job_type": _fix_job_type("Full-time", title, clean_text),
        "description": clean_text[:4000],
        "date_posted": datetime.date.today().isoformat(),
        "site": "bayt",
        "job_url": url,
        "apply_url": apply_url or None,
        "is_easy_apply": is_ea
    }


def _scrape_generic(url: str, raw_text: str = "") -> dict:
    """Universal scraper for any job board or ATS (Greenhouse, Lever, Workday, etc.)."""
    from curl_cffi import requests as c_requests
    
    # If user provided raw text directly
    if raw_text and len(raw_text.strip()) > 50:
        ai_data = extract_job_page_with_ai(raw_text[:12000])
        if ai_data and not ai_data.get("error"):
            return {
                "title": ai_data.get("title", "Unknown"),
                "company": ai_data.get("company", "Unknown"),
                "location": ai_data.get("location", "Not specified"),
                "job_type": _fix_job_type(ai_data.get("job_type", "Not specified")),
                "description": raw_text,
                "date_posted": _parse_relative_date(ai_data.get("date_posted")),
                "site": "web",
                "job_url": url
            }

    html_content = ""
    try:
        r = c_requests.get(url, impersonate="chrome120", timeout=12)
        if r.status_code == 200:
            html_content = r.text
    except Exception as e:
        logger.debug(f"curl_cffi fetch failed for {url}: {e}")

    rendered_html = ""
    # 1. Check Schema.org JSON-LD
    if html_content:
        json_ld = extract_json_ld_job(html_content)
        if json_ld and json_ld.get("title") and len(json_ld.get("description", "")) > 30:
            domain = urllib.parse.urlparse(url).netloc.replace("www.", "").split(".")[0]
            apply_u = resolve_canonical_apply_url(json_ld.get("apply_url") or "")
            embedded_u = extract_embedded_apply_url(html_content=html_content, text_content=json_ld.get("description", ""))
            return {
                "title": json_ld["title"],
                "company": json_ld.get("company") or "Unknown",
                "location": json_ld.get("location") or "Not specified",
                "job_type": _fix_job_type(json_ld.get("job_type", "Not specified")),
                "description": json_ld["description"],
                "date_posted": _parse_relative_date(json_ld.get("date_posted")),
                "site": domain or "web",
                "job_url": url,
                "apply_url": apply_u or embedded_u or None,
                "is_easy_apply": json_ld.get("is_easy_apply")
            }

    # 2. Extract HTML text content
    clean_text = ""
    if html_content:
        soup = BeautifulSoup(html_content, "html.parser")
        for s in soup(["script", "style", "svg", "nav", "footer", "noscript"]):
            s.decompose()
        clean_text = soup.get_text(separator=" \n ", strip=True)

    # 3. If HTML was empty or blocked, try browser fallback
    if not clean_text or len(clean_text) < 100:
        try:
            from scrapers.playwright_scraper import launch_persistent_browser, USER_DATA_DIR
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                context = launch_persistent_browser(p, user_data_dir=USER_DATA_DIR, headless=True)
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1500)
                rendered_html = page.content()
                json_ld = extract_json_ld_job(rendered_html)
                if json_ld and json_ld.get("title") and len(json_ld.get("description", "")) > 30:
                    domain = urllib.parse.urlparse(url).netloc.replace("www.", "").split(".")[0]
                    apply_u = resolve_canonical_apply_url(json_ld.get("apply_url") or "")
                    embedded_u = extract_embedded_apply_url(html_content=rendered_html, text_content=json_ld.get("description", ""))
                    return {
                        "title": json_ld["title"],
                        "company": json_ld.get("company") or "Unknown",
                        "location": json_ld.get("location") or "Not specified",
                        "job_type": _fix_job_type(json_ld.get("job_type", "Not specified")),
                        "description": json_ld["description"],
                        "date_posted": _parse_relative_date(json_ld.get("date_posted")),
                        "site": domain or "web",
                        "job_url": url,
                        "apply_url": apply_u or embedded_u or None,
                        "is_easy_apply": json_ld.get("is_easy_apply")
                    }
                clean_text = page.evaluate("() => document.body.innerText")
                context.close()
        except Exception as e:
            logger.warning(f"Browser fallback failed for {url}: {e}")

    if not clean_text or len(clean_text) < 40:
        raise ValueError(f"Could not load or extract text from {url}. Please verify the link or paste the text.")

    # 4. Extract embedded apply link from HTML or plain text
    embedded_apply = extract_embedded_apply_url(
        html_content=html_content or rendered_html,
        text_content=clean_text
    )

    # 5. AI extraction via Gemini Flash Lite
    ai_data = extract_job_page_with_ai(clean_text[:12000])
    if ai_data and not ai_data.get("error"):
        domain = urllib.parse.urlparse(url).netloc.replace("www.", "").split(".")[0]
        return {
            "title": ai_data.get("title", "Unknown"),
            "company": ai_data.get("company", "Unknown"),
            "location": ai_data.get("location", "Not specified"),
            "job_type": _fix_job_type(ai_data.get("job_type", "Not specified")),
            "description": clean_text[:4000],
            "date_posted": _parse_relative_date(ai_data.get("date_posted")),
            "site": domain or "web",
            "job_url": url,
            "apply_url": embedded_apply or None
        }

    raise ValueError("AI failed to extract structured job details from page content.")


# ---------------------------------------------------------------------------
# Main Public Interface
# ---------------------------------------------------------------------------

def scrape_job_from_url(url: str, scraper_type: str = "auto", raw_text: str = "", is_scholarship: bool = False) -> dict:
    """
    Main entry point to scrape, normalize, score, and prepare a job dictionary
    ready for database insertion.
    """
    url = _normalize_url(url)
    if not url and not raw_text:
        raise ValueError("Please provide a valid job URL or job post text.")

    if url:
        from core.database import is_job_seen, get_job_by_url
        if is_job_seen(url):
            cached = get_job_by_url(url)
            if cached and cached.get("title") and cached.get("title") not in ["Unknown", "Not specified", ""]:
                logger.info(f"⏭️ URL already in database, skipping re-scrape: {url}")
                return cached

    has_scholarship_tag = is_scholarship or bool(re.search(r'(?:#scholarship|\bscholarships?\b|\bfellowships?\b|\bمنحة\b|\bمنح\b)', f"{url} {raw_text}", re.IGNORECASE))

    # Resolve lnkd.in short links before determining scraper type
    if url and 'lnkd.in/' in url:
        try:
            from curl_cffi import requests as c_requests
            r = c_requests.get(url, impersonate='chrome120', timeout=10)
            if r.url and 'linkedin.com' in r.url.lower():
                url = r.url.split('?')[0]
        except Exception:
            pass

    # Determine scraper type
    if not scraper_type or scraper_type == "auto":
        scraper_type = detect_scraper_type(url)

    logger.info(f"Scraping job using engine '{scraper_type}' from {url or 'raw text'}")

    raw_job = None
    if scraper_type == "linkedin_job":
        raw_job = _scrape_linkedin_job(url)
    elif scraper_type == "linkedin_post":
        raw_job = _scrape_linkedin_post(url, raw_text=raw_text)
    elif scraper_type == "wuzzuf":
        raw_job = _scrape_wuzzuf(url)
    elif scraper_type == "tanqeeb":
        raw_job = _scrape_tanqeeb(url)
    elif scraper_type == "bayt":
        raw_job = _scrape_bayt(url)
    else:
        # Generic, glassdoor, indeed, etc.
        raw_job = _scrape_generic(url, raw_text=raw_text)

    if not raw_job or not raw_job.get("title") or raw_job.get("title") in ["Unknown", "Not specified", ""]:
        # Try generic fallback if specific engine failed
        if scraper_type != "generic":
            logger.info("Specific scraper yielded empty result, trying universal generic scraper...")
            raw_job = _scrape_generic(url, raw_text=raw_text)

    if not raw_job or not raw_job.get("title"):
        raise ValueError("Could not extract job title and details from this link.")

    raw_job["job_url"] = raw_job.get("job_url") or url or ""
    raw_job["site"] = raw_job.get("site") or detect_scraper_type(url)
    if has_scholarship_tag:
        raw_job["is_scholarship"] = True

    # Deduplication check: if apply_url was extracted and is a valid specific destination URL
    # already saved in the database, return cached record to prevent duplicate scraping/insertion
    apply_url = (raw_job.get("apply_url") or "").strip()
    if apply_url and is_valid_specific_apply_url(apply_url, job_url=url):
        from core.database import is_job_seen, get_job_by_url
        if is_job_seen(apply_url):
            cached = get_job_by_url(apply_url)
            if cached and cached.get("title") and cached.get("title") not in ["Unknown", "Not specified", ""]:
                logger.info(f"⏭️ Apply URL already in database, returning cached job: {apply_url}")
                return cached

    # Re-inject if apply_url points to another supported scraped platform
    if raw_job.get("apply_url"):
        raw_job["apply_url"] = resolve_canonical_apply_url(raw_job["apply_url"])
        from scrapers.common import reinject_scraped_job
        resolved_job = reinject_scraped_job(raw_job)
        if resolved_job is not None:
            raw_job = resolved_job

    job_dict = normalize_job_dict(raw_job)
    score_job_dict(job_dict, config=load_latest_config())
    job_dict["relevance_score"] = float(job_dict["relevance_score"])

    return job_dict
