#!/usr/bin/env python3
"""
Script to parse WhatsApp chat export and add job opportunities to the database.
Usage: python scripts/add_jobs_from_whatsapp_chat.py <chat_file_path>
"""

import os
import sys
import re
import json
from datetime import datetime
from typing import List, Dict, Any, Set

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.database import save_or_update_job, get_job_by_url
from scrapers.link_scraper import scrape_job_from_url

URL_REGEX = re.compile(r'https?://[^\s<>"\']+|www\.[^\s<>"\']+')


def clean_url(url_match: str) -> str:
    """Trims trailing punctuation attached to URLs in chat messages."""
    url = url_match.strip()
    while url and url[-1] in '.,;:!?) "\'<>':
        url = url[:-1]
    if url.startswith('www.'):
        url = 'https://' + url
    return url


def extract_urls_from_text(text: str) -> List[str]:
    """Extract all valid URLs from a message, cleaning punctuation."""
    found_urls = URL_REGEX.findall(text or '')
    cleaned = [clean_url(u) for u in found_urls if len(clean_url(u)) > 8]
    return [u for u in cleaned if 'whatsapp.com/channel/' not in u.lower()]


def _flush_txt_message(current_msg: Dict[str, Any], current_text_lines: List[str], messages: List[Dict[str, Any]]) -> None:
    """Flush a collected message to the messages list."""
    full_text = '\n'.join(current_text_lines)
    urls = list(dict.fromkeys(extract_urls_from_text(full_text)))
    current_msg['text'] = full_text
    current_msg['urls'] = urls

    # Skip messages that are solely WhatsApp channel links
    if not urls and 'whatsapp.com/channel/' in full_text.lower() and len(full_text.strip().splitlines()) == 1:
        return

    # Check if all URLs are just root/homepage URLs (path is empty or '/' and no query string)
    def is_root_url(u: str) -> bool:
        from urllib.parse import urlparse
        try:
            parsed = urlparse(u)
            return parsed.path in ('', '/') and not parsed.query
        except Exception:
            return False

    is_text_only = len(full_text) > 120 and urls and all(is_root_url(u) for u in urls)

    for url in urls:
        messages.append({
            'url': '' if is_text_only else url,
            'text': full_text,
            'status': current_msg['status'],
            'is_scholarship': current_msg.get('is_scholarship', False),
            'is_applied': current_msg.get('is_applied', False),
            'is_liked': current_msg.get('is_liked', False),
            'is_text_only': is_text_only,
            'msg_date': current_msg.get('msg_date')
        })

    if not urls:
        messages.append({
            'url': '',
            'text': full_text[:5000],
            'status': current_msg['status'],
            'is_scholarship': current_msg.get('is_scholarship', False),
            'is_applied': current_msg.get('is_applied', False),
            'is_liked': current_msg.get('is_liked', False),
            'is_text_only': True,
            'msg_date': current_msg.get('msg_date')
        })


def parse_whatsapp_chat_txt_format(content: str) -> List[Dict[str, Any]]:
    """
    Parse WhatsApp chat content in .txt format where tags like #liked are on separate lines.
    Format: [date, time] Person: message
    Multi-line messages are supported, and tags appear on lines following the message.
    """
    messages = []
    lines = content.split('\n')

    current_msg = None
    current_text_lines = []

    for line in lines:
        # Match user messages: [date, time] Person: message - note "You" not "You:"
        match = re.match(r'\[([\d/]+),?\s*[\d:]+\s*(?:AM|PM)?\]\s*You:\s*(.+)', line, re.IGNORECASE)
        if match:
            # Save previous message if exists
            if current_msg:
                _flush_txt_message(current_msg, current_text_lines, messages)

            # Start new message
            text = match.group(2).strip()
            msg_date_str = match.group(1).strip()
            urls = extract_urls_from_text(text)

            is_scholarship = bool(re.search(r'scholarships?|fellowships?|منحة|منح', text, re.IGNORECASE))

            # Parse the date string to YYYY-MM-DD
            msg_date = None
            for fmt in ('%m/%d/%y', '%m/%d/%Y'):
                try:
                    msg_date = datetime.strptime(msg_date_str, fmt).strftime('%Y-%m-%d')
                    break
                except ValueError:
                    continue

            current_msg = {
                'text': text,
                'urls': urls,
                'is_scholarship': is_scholarship,
                'is_applied': False,
                'is_liked': False,
                'status': 'pending',
                'is_text_only': False,
                'msg_date': msg_date
            }
            current_text_lines = [text]
            continue

        # Check for tags on separate lines (before checking for text continuation)
        if current_msg:
            stripped = line.strip()
            tag = stripped.lower()
            if tag == '#liked':
                current_msg['is_liked'] = True
                current_msg['status'] = 'liked'
            elif tag == '#applied':
                current_msg['is_applied'] = True
                current_msg['status'] = 'applied'
            elif tag == '#scholarship':
                current_msg['is_scholarship'] = True
            elif tag == '#fellowship':
                current_msg['is_scholarship'] = True
            # Only add to text lines if not a tag and not Job Agent message
            elif 'Job Agent:' not in line:
                if stripped:
                    current_text_lines.append(stripped)
            # Job Agent message - flush current message
            elif 'You:' not in line:
                _flush_txt_message(current_msg, current_text_lines, messages)
                current_msg = None
                current_text_lines = []

    # Save final message
    if current_msg:
        _flush_txt_message(current_msg, current_text_lines, messages)

    return messages


def parse_whatsapp_chat_md_format(content: str) -> List[Dict[str, Any]]:
    """
    Parse WhatsApp chat content in .md format with markdown links and tags.
    Format: [time] **You:** <content>
    """
    messages = []
    lines = content.split('\n')

    for line in lines:
        # Match user messages: [time] **You:** <content>
        match = re.match(r'\[[\d:]+\s*(?:AM|PM)?\]\s*\*\*You:\*\*\s*(.+)', line)
        if match:
            text = match.group(1).strip()
            if not text:
                continue

            # Detect tags
            is_liked = '#liked' in text.lower()
            is_applied = bool(re.search(r'#\bapplied\b', text, re.IGNORECASE))
            is_scholarship = bool(re.search(r'#?\s*scholarships?|#?\s*fellowships?|\bscholarship\b', text, re.IGNORECASE))

            # Extract URLs
            urls = extract_urls_from_text(text)

            # Clean text
            text_clean = re.sub(r'#liked|#applied|#scholarship|#scholarships?\b|#fellowship|#fellowships?\b', '', text, flags=re.IGNORECASE).strip()

            # Determine status
            if is_applied:
                status = 'applied'
            elif is_liked:
                status = 'liked'
            else:
                status = 'pending'

            if urls:
                for url in urls:
                    messages.append({
                        'url': url,
                        'text': text_clean,
                        'status': status,
                        'is_scholarship': is_scholarship,
                        'is_applied': is_applied,
                        'is_liked': is_liked,
                        'is_text_only': False
                    })
            else:
                # Text-only message
                messages.append({
                    'url': '',
                    'text': text_clean[:5000],
                    'status': status,
                    'is_scholarship': is_scholarship,
                    'is_applied': is_applied,
                    'is_liked': is_liked,
                    'is_text_only': True
                })

    return messages


def parse_whatsapp_chat(filepath: str) -> List[Dict[str, Any]]:
    """
    Parse a WhatsApp chat export file and extract user messages with job opportunities.
    Detects file format automatically.
    Returns list of dicts with: url, text, is_liked, is_scholarship, is_applied
    """
    if not os.path.exists(filepath):
        print(f"Error: File not found: {filepath}")
        return []

    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    # Detect format by checking for markdown links or specific patterns
    if '**You:**' in content:
        return parse_whatsapp_chat_md_format(content)
    else:
        return parse_whatsapp_chat_txt_format(content)


def add_job_from_message(msg: Dict[str, Any], dedup_tracker: Set[str]) -> Dict[str, Any]:
    """
    Scrape and add a single job from a parsed message.
    Returns result dict with status and details.
    """
    url = msg.get('url', '')
    text = msg.get('text', '')
    is_scholarship = msg.get('is_scholarship', False)
    is_liked = msg.get('is_liked', False)
    is_applied = msg.get('is_applied', False)
    is_text_only = msg.get('is_text_only', False)
    msg_date = msg.get('msg_date')

    try:
        # Scrape job details
        if url:
            job_dict = scrape_job_from_url(url=url, raw_text=text, scraper_type='auto', is_scholarship=is_scholarship)
        else:
            # Text-only message
            job_dict = scrape_job_from_url(url='', raw_text=text, scraper_type='generic', is_scholarship=is_scholarship)
            if text and not job_dict.get('description'):
                job_dict['description'] = text

        if not job_dict or not job_dict.get('title'):
            return {'status': 'error', 'reason': 'Could not extract job details'}

        # Skip if score is non-positive (not related) and not liked/applied/scholarship
        score = job_dict.get('relevance_score', 0)
        if score <= 0 and not is_liked and not is_scholarship and not is_applied:
            return {'status': 'pruned', 'reason': f'Job relevance score ({score}) <= 0, not related', 'score': score}

        # Set status
        job_dict['status'] = 'liked' if is_liked else ('pending' if not is_applied else 'liked')
        job_dict['is_applied'] = 1 if is_applied else 0
        job_dict['is_scholarship'] = is_scholarship or job_dict.get('is_scholarship', False)
        job_dict['apply_status'] = 'applied' if is_applied else 'unapplied'

        if is_applied and not job_dict.get('applied_at'):
            job_dict['applied_at'] = datetime.now().isoformat()
            if not job_dict.get('apply_channel'):
                job_dict['apply_channel'] = 'manual'

        # For text-only messages, use the WhatsApp message date if available and job date is today (default)
        if is_text_only and msg_date and job_dict.get('date_posted') == datetime.now().strftime('%Y-%m-%d'):
            job_dict['date_posted'] = msg_date

        # Update the URL if it was extracted from text (like Impact Hackathon)
        if not url and job_dict.get('job_url'):
            url = job_dict['job_url']

        # Save to database
        force_pending = not is_liked and not is_applied
        saved_job, is_new = save_or_update_job(job_dict, force_pending=force_pending)

        # Track URL to prevent duplicates
        if url:
            dedup_tracker.add(url)

        return {
            'status': 'added' if is_new else 'updated',
            'title': saved_job.get('title'),
            'company': saved_job.get('company'),
            'url': url,
            'is_new': is_new,
            'score': score
        }

    except Exception as e:
        return {'status': 'error', 'error': str(e)}


def process_whatsapp_chat_file(filepath: str, dry_run: bool = False) -> Dict[str, Any]:
    """
    Main function to process WhatsApp chat file and add jobs.
    If dry_run=True, only prints what would be done without saving.
    """
    print(f"\n{'='*60}")
    print(f"Processing WhatsApp chat: {filepath}")
    print(f"Dry run: {dry_run}")
    print(f"{'='*60}\n")

    messages = parse_whatsapp_chat(filepath)

    # Load existing URLs to track duplicates before processing
    dedup_tracker: Set[str] = set()

    results = {
        'total_messages': len(messages),
        'added': [],
        'updated': [],
        'duplicates': [],
        'errors': [],
        'pruned': []
    }

    for msg in messages:
        url = msg.get('url', '')

        # Check if URL already in dedup tracker (already processed this batch)
        if url and url in dedup_tracker:
            results['duplicates'].append({'url': url, 'reason': 'Already processed this batch'})
            continue

        # Check if already in database
        existing = None
        if url:
            existing = get_job_by_url(url)

        if existing and not (msg.get('is_liked') or msg.get('is_applied')):
            # Job exists and no new status - skip
            results['duplicates'].append({
                'url': url,
                'title': existing.get('title'),
                'existing_status': existing.get('status')
            })
            print(f"[DUPLICATE] {existing.get('title')} @ {existing.get('company')} (status: {existing.get('status')})")
            if url:
                dedup_tracker.add(url)
            continue

        if dry_run:
            status = msg.get('status', 'pending').upper()
            print(f"[WOULD ADD] {status}: {url or 'TEXT'} - {msg.get('text', '')[:50]}...")
        else:
            result = add_job_from_message(msg, dedup_tracker)
            if result['status'] in ('added', 'updated'):
                if result['is_new']:
                    results['added'].append(result)
                else:
                    results['updated'].append(result)
                print(f"[{result['status'].upper()}] {result.get('title')} @ {result.get('company')} (score: {result.get('score', '?')})")
            elif result['status'] == 'duplicate':
                results['duplicates'].append({'url': url, 'reason': result.get('reason')})
                print(f"[DUPLICATE] {result.get('reason')}")
            elif result['status'] == 'pruned':
                results['pruned'].append(result)
                print(f"[PRUNED] {result.get('reason')}")
            else:
                results['errors'].append(result)
                print(f"[ERROR] {result.get('error', 'Unknown error')}")

    return results


def main():
    if len(sys.argv) < 2:
        default_path = r'D:\whatsapp_Job Agent\chat.md'
        if os.path.exists(default_path):
            filepath = default_path
        else:
            print("Usage: python add_jobs_from_whatsapp_chat.py <chat_file_path>")
            print("  Default will use: D:\\whatsapp_Job Agent\\chat.md")
            sys.exit(1)
    else:
        filepath = sys.argv[1]

    if '--dry-run' in sys.argv:
        dry_run = True
    else:
        dry_run = False

    results = process_whatsapp_chat_file(filepath, dry_run=dry_run)

    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    print(f"Total messages found: {results['total_messages']}")
    print(f"Added: {len(results['added'])}")
    print(f"Updated: {len(results['updated'])}")
    print(f"Duplicates: {len(results['duplicates'])}")
    print(f"Pruned (not related): {len(results['pruned'])}")
    print(f"Errors: {len(results['errors'])}")
    print(f"{'='*60}\n")

    if not dry_run:
        # Save results to output file
        output_dir = os.path.join(BASE_DIR, 'output')
        os.makedirs(output_dir, exist_ok=True)
        output_file = os.path.join(output_dir, 'whatsapp_chat_processing_results.json')
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(results, f, indent=2, ensure_ascii=False)
        print(f"Results saved to: {output_file}")


if __name__ == '__main__':
    main()