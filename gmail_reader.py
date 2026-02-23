#!/usr/bin/env python3
"""Gmail API reader for M365 credential emails from Pax8."""

import os
import sys
import base64
import json
import re
import html
import csv
from datetime import datetime
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# Gmail API scope - read-only access
SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

# Pax8 credential email sender and subject pattern
PAX8_SENDER = 'noReply@pax8.com'
PAX8_SUBJECT_PATTERN = r'Microsoft Software Order Fulfilled for (.+)'

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(SCRIPT_DIR, 'credentials.json')
TOKEN_FILE = os.path.join(SCRIPT_DIR, 'token.json')
MASTER_CSV = os.path.join(SCRIPT_DIR, 'output', 'master_credentials.csv')
ACTIVE_COMPANIES_CACHE = os.path.join(SCRIPT_DIR, 'output', 'active_companies.json')

# Early test orders - credentials delivered to different email, exclude from tracking
EXCLUDED_COMPANIES = {
    'Anchor Accounting & Tax',
    'Bella Luna',
    'Blue Sky Tax Services',
    'Casa De Falafel',
    'Digital Pathway LLC',
    'Earth Works Plant Nursery',
    'Garland Taylor CPA PC',
    'Henry Street Deli Mart',
    'Montana Accounting Group',
    'Willow Wood Market Cafe',
}


def get_gmail_service():
    """Authenticate and return Gmail API service."""
    creds = None

    # Load existing token if available
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    # If no valid credentials, authenticate
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                print(f"Error: {CREDENTIALS_FILE} not found")
                return None
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)

        # Save credentials for next run
        with open(TOKEN_FILE, 'w') as token:
            token.write(creds.to_json())

    return build('gmail', 'v1', credentials=creds)


def get_email_body(payload):
    """Extract email body from payload."""
    body = ""

    if 'body' in payload and payload['body'].get('data'):
        body = base64.urlsafe_b64decode(payload['body']['data']).decode('utf-8', errors='ignore')

    if 'parts' in payload:
        for part in payload['parts']:
            mime_type = part.get('mimeType', '')
            if mime_type == 'text/plain' and part.get('body', {}).get('data'):
                body = base64.urlsafe_b64decode(part['body']['data']).decode('utf-8', errors='ignore')
                break
            elif mime_type == 'text/html' and part.get('body', {}).get('data') and not body:
                body = base64.urlsafe_b64decode(part['body']['data']).decode('utf-8', errors='ignore')
            elif 'parts' in part:
                # Nested multipart
                for subpart in part['parts']:
                    if subpart.get('mimeType') == 'text/plain' and subpart.get('body', {}).get('data'):
                        body = base64.urlsafe_b64decode(subpart['body']['data']).decode('utf-8', errors='ignore')
                        break

    return body


def parse_m365_credentials(email_body, subject):
    """
    Parse M365 credentials from Pax8 email body.

    Handles passwords with special characters by using specific HTML patterns.
    The email format is:
        <strong>Login ID:</strong> admin@domain.onmicrosoft.com <br>
        <strong>Password:</strong> SomePass123/</li>
    """
    credentials = {
        'company_name': None,
        'login_id': None,
        'password': None,
        'raw_match': None
    }

    # Extract company name from subject
    subject_match = re.search(PAX8_SUBJECT_PATTERN, subject)
    if subject_match:
        credentials['company_name'] = html.unescape(subject_match.group(1).strip())

    # Pattern for Login ID - ends at whitespace or <br> tag
    # Login ID is an email, so it won't have special chars that break parsing
    login_pattern = r'<strong>Login ID:</strong>\s*([^\s<]+)'
    login_match = re.search(login_pattern, email_body, re.IGNORECASE)
    if login_match:
        credentials['login_id'] = html.unescape(login_match.group(1).strip())

    # Pattern for Password - capture everything between Password: and </li>
    # This safely handles passwords with /, <, >, &, etc.
    # The password ends at the closing </li> tag
    password_pattern = r'<strong>Password:</strong>\s*(.+?)</li>'
    password_match = re.search(password_pattern, email_body, re.IGNORECASE | re.DOTALL)
    if password_match:
        # Get raw password, unescape HTML entities
        raw_password = password_match.group(1).strip()
        # Remove any trailing HTML tags that might have snuck in
        raw_password = re.sub(r'<[^>]+>$', '', raw_password).strip()
        credentials['password'] = html.unescape(raw_password)

    # Store raw match for debugging
    if login_match and password_match:
        credentials['raw_match'] = email_body[login_match.start():password_match.end()]

    return credentials


def get_pax8_credential_emails(service, max_results=50):
    """Search for Pax8 credential emails and extract credentials."""
    # Search for emails from Pax8 with the order fulfilled subject
    query = f'from:{PAX8_SENDER} subject:"Microsoft Software Order Fulfilled"'

    # Paginate through all results up to max_results
    messages = []
    page_token = None
    while len(messages) < max_results:
        page_size = min(500, max_results - len(messages))
        params = dict(userId='me', maxResults=page_size, q=query)
        if page_token:
            params['pageToken'] = page_token
        results = service.users().messages().list(**params).execute()
        page_messages = results.get('messages', [])
        if not page_messages:
            break
        messages.extend(page_messages)
        page_token = results.get('nextPageToken')
        if not page_token:
            break

    if not messages:
        print("No Pax8 credential emails found.")
        return []

    print(f"  Found {len(messages)} credential emails to process...")

    credentials_list = []

    for msg in messages:
        message = service.users().messages().get(
            userId='me',
            id=msg['id'],
            format='full'
        ).execute()

        headers = message.get('payload', {}).get('headers', [])
        subject = next((h['value'] for h in headers if h['name'].lower() == 'subject'), '')
        date = next((h['value'] for h in headers if h['name'].lower() == 'date'), '')

        body = get_email_body(message.get('payload', {}))
        creds = parse_m365_credentials(body, subject)

        if creds['login_id'] and creds['password']:
            creds['email_date'] = date
            creds['email_id'] = msg['id']
            credentials_list.append(creds)

    return credentials_list


def list_recent_emails(service, max_results=20):
    """List recent emails."""
    results = service.users().messages().list(
        userId='me',
        maxResults=max_results,
        labelIds=['INBOX']
    ).execute()

    messages = results.get('messages', [])

    if not messages:
        print("No messages found.")
        return []

    print(f"\n{'='*80}")
    print(f"RECENT {len(messages)} EMAILS")
    print(f"{'='*80}\n")

    for i, msg in enumerate(messages, 1):
        message = service.users().messages().get(
            userId='me',
            id=msg['id'],
            format='full'
        ).execute()

        headers = message.get('payload', {}).get('headers', [])
        subject = next((h['value'] for h in headers if h['name'].lower() == 'subject'), '(no subject)')
        from_addr = next((h['value'] for h in headers if h['name'].lower() == 'from'), '(unknown)')
        date = next((h['value'] for h in headers if h['name'].lower() == 'date'), '(unknown)')

        print(f"[{i}] From: {from_addr}")
        print(f"    Subject: {subject}")
        print(f"    Date: {date}")
        print(f"    ID: {msg['id']}")
        print()

    return messages


def read_email(service, msg_id):
    """Read full email content."""
    message = service.users().messages().get(
        userId='me',
        id=msg_id,
        format='full'
    ).execute()

    headers = message.get('payload', {}).get('headers', [])
    subject = next((h['value'] for h in headers if h['name'].lower() == 'subject'), '(no subject)')
    from_addr = next((h['value'] for h in headers if h['name'].lower() == 'from'), '(unknown)')
    date = next((h['value'] for h in headers if h['name'].lower() == 'date'), '(unknown)')

    body = get_email_body(message.get('payload', {}))

    print(f"\n{'='*80}")
    print(f"EMAIL DETAILS")
    print(f"{'='*80}")
    print(f"From: {from_addr}")
    print(f"Subject: {subject}")
    print(f"Date: {date}")
    print(f"{'='*80}")
    print(f"BODY:")
    print(f"{'='*80}")
    print(body[:8000] if len(body) > 8000 else body)
    print(f"{'='*80}\n")

    return body


def read_email_by_index(service, index):
    """Read email by list index (1-based)."""
    results = service.users().messages().list(
        userId='me',
        maxResults=20,
        labelIds=['INBOX']
    ).execute()
    messages = results.get('messages', [])

    idx = index - 1
    if 0 <= idx < len(messages):
        return read_email(service, messages[idx]['id'])
    else:
        print(f"Invalid index: {index}")
        return None


def print_credentials_table(credentials_list):
    """Print credentials in a formatted table."""
    if not credentials_list:
        print("No credentials found.")
        return

    print(f"\n{'='*100}")
    print(f"EXTRACTED M365 CREDENTIALS ({len(credentials_list)} found)")
    print(f"{'='*100}\n")

    for i, creds in enumerate(credentials_list, 1):
        print(f"[{i}] Company: {creds['company_name']}")
        print(f"    Login:    {creds['login_id']}")
        print(f"    Password: {creds['password']}")
        print(f"    Date:     {creds['email_date']}")
        print()


def save_credentials_to_file(credentials_list, filename=None):
    """Save credentials to a JSON file."""
    if not filename:
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = os.path.join(SCRIPT_DIR, 'output', f'm365_credentials_{timestamp}.json')

    # Ensure output directory exists
    os.makedirs(os.path.dirname(filename), exist_ok=True)

    # Remove raw_match from output (it's for debugging only)
    output = []
    for creds in credentials_list:
        output.append({
            'company_name': creds['company_name'],
            'login_id': creds['login_id'],
            'password': creds['password'],
            'email_date': creds['email_date']
        })

    with open(filename, 'w') as f:
        json.dump(output, f, indent=2)

    print(f"Saved {len(output)} credentials to: {filename}")
    return filename


def normalize_company_name(name):
    """Normalize company name for matching."""
    if not name:
        return ""
    # Lowercase, remove punctuation, collapse whitespace
    name = name.lower()
    name = re.sub(r'[^\w\s]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def fuzzy_match_company(target, candidates, threshold=0.95):
    """Find best fuzzy match for target in candidates dict.

    Returns (matched_key, score) or (None, 0) if no good match.
    """
    from difflib import SequenceMatcher

    best_match = None
    best_score = 0

    for key in candidates:
        # Try sequence matching
        score = SequenceMatcher(None, target, key).ratio()

        # Boost score if one contains the other
        if target in key or key in target:
            score = max(score, 0.8)

        if score > best_score and score >= threshold:
            best_score = score
            best_match = key

    return best_match, best_score


def sync_active_companies_from_pax8(workers=5):
    """Fetch all companies with active subscriptions from Pax8 API."""
    from pax8_automation import Pax8Client
    from concurrent.futures import ThreadPoolExecutor, as_completed

    print("Syncing companies from Pax8 API...")
    client = Pax8Client()
    print("  Authenticating...")
    client.authenticate()
    print("  Authenticated!")

    # First, collect all companies
    all_companies = []
    page = 0
    size = 100

    while True:
        print(f"  Fetching companies page {page}...")
        result = client._request('GET', '/companies', params={'page': page, 'size': size})
        if not result:
            print("  No result from API")
            break

        companies_on_page = result.get('content', []) or []
        page_info = result.get('page', {}) or {}
        total_pages = page_info.get('totalPages', 1)
        total_elements = page_info.get('totalElements', 0)
        print(f"  Page {page + 1}/{total_pages} - {len(companies_on_page)} companies ({total_elements} total)")

        all_companies.extend(companies_on_page)

        if page >= total_pages - 1:
            break
        page += 1

    print(f"\n  Checking subscriptions for {len(all_companies)} companies with {workers} workers...")

    # Check subscriptions in parallel
    active_companies = []
    checked = 0

    def check_company(company):
        company_id = company.get('id')
        company_name = company.get('name', '')
        subs = client.get_company_subscriptions(company_id)
        active_subs = [s for s in subs if s.get('status') in ['Active', 'Pending']]
        return company_id, company_name, active_subs

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(check_company, c): c for c in all_companies}

        for future in as_completed(futures):
            checked += 1
            company_id, company_name, active_subs = future.result()

            if active_subs:
                print(f"    [{checked}/{len(all_companies)}] {company_name} - ACTIVE ({len(active_subs)} subs)")
                active_companies.append({
                    'company_id': company_id,
                    'company_name': company_name,
                    'subscription_count': len(active_subs),
                    'subscription_ids': [s.get('id') for s in active_subs]
                })
            else:
                print(f"    [{checked}/{len(all_companies)}] {company_name} - no active subs")

    # Save to cache
    os.makedirs(os.path.dirname(ACTIVE_COMPANIES_CACHE), exist_ok=True)
    with open(ACTIVE_COMPANIES_CACHE, 'w') as f:
        json.dump({
            'synced_at': datetime.now().isoformat(),
            'companies': active_companies
        }, f, indent=2)

    print(f"Synced {len(active_companies)} companies with active subscriptions")
    return active_companies


def load_provisioned_companies(use_api_cache=True):
    """Load companies with active subscriptions. Merges API cache and local subscription files."""
    companies = {}

    # Load from API cache
    if use_api_cache and os.path.exists(ACTIVE_COMPANIES_CACHE):
        try:
            with open(ACTIVE_COMPANIES_CACHE, 'r') as f:
                cache = json.load(f)
                for company in cache.get('companies', []):
                    company_name = company.get('company_name', '')
                    if company_name in EXCLUDED_COMPANIES:
                        continue
                    normalized = normalize_company_name(company_name)
                    if normalized and normalized not in companies:
                        companies[normalized] = {
                            'original_name': company_name,
                            'company_id': company.get('company_id', ''),
                            'subscription_ids': company.get('subscription_ids', []),
                            'source': 'pax8_api'
                        }
        except (json.JSONDecodeError, IOError):
            pass

    # Also load from local subscription files to catch any not yet in API cache
    subscriptions_dir = os.path.join(SCRIPT_DIR, 'output', 'subscriptions')
    if os.path.exists(subscriptions_dir):
        for filename in os.listdir(subscriptions_dir):
            if filename.endswith('.json'):
                filepath = os.path.join(subscriptions_dir, filename)
                try:
                    with open(filepath, 'r') as f:
                        data = json.load(f)
                        for item in data:
                            if item.get('status') != 'Success':
                                continue
                            company_name = item.get('company_name') or item.get('company', '')
                            if company_name in EXCLUDED_COMPANIES:
                                continue
                            normalized = normalize_company_name(company_name)
                            if normalized and normalized not in companies:
                                companies[normalized] = {
                                    'original_name': company_name,
                                    'company_id': item.get('company_id', ''),
                                    'subscription_ids': [item.get('subscription_id', item.get('existing_subscription_id', ''))],
                                    'source': 'local_files'
                                }
                except (json.JSONDecodeError, IOError):
                    continue

    return companies


def build_master_csv(credentials_list):
    """Build master CSV comparing ordered companies with received credentials."""
    os.makedirs(os.path.dirname(MASTER_CSV), exist_ok=True)
    from email.utils import parsedate_to_datetime

    # Load all successfully ordered companies
    ordered = load_provisioned_companies()

    # Build credentials lookup by normalized name
    creds_by_name = {}
    for creds in credentials_list:
        normalized = normalize_company_name(creds['company_name'])
        if normalized not in creds_by_name:
            creds_by_name[normalized] = creds

    # Build rows for ordered companies
    rows = []
    received_count = 0
    waiting = []
    fuzzy_matches = []
    used_creds = set()

    for normalized, company_info in ordered.items():
        # First try exact match
        creds = creds_by_name.get(normalized)

        # If no exact match, try fuzzy matching
        if not creds:
            match_key, score = fuzzy_match_company(normalized, creds_by_name)
            if match_key and match_key not in used_creds:
                creds = creds_by_name[match_key]
                fuzzy_matches.append((company_info['original_name'], creds['company_name'], score))

        if creds:
            used_creds.add(normalize_company_name(creds['company_name']))

        row = {
            'company_name': company_info['original_name'],
            'login_id': creds['login_id'] if creds else '',
            'password': creds['password'] if creds else '',
            'email_date': creds['email_date'] if creds else '',
            'status': 'Received' if creds else 'Waiting'
        }
        rows.append(row)
        if creds:
            received_count += 1
        else:
            waiting.append(company_info['original_name'])

    # Sort: Received first (by date), then Waiting (alphabetically)
    def sort_key(x):
        if x['status'] == 'Received':
            return (0, parsedate_to_datetime(x['email_date']))
        else:
            return (1, x['company_name'].lower())

    rows.sort(key=sort_key)

    # Write CSV
    fieldnames = ['company_name', 'login_id', 'password', 'email_date', 'status']
    with open(MASTER_CSV, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    # Summary
    print(f"\n{'='*60}")
    print(f"CREDENTIAL STATUS REPORT")
    print(f"{'='*60}")
    print(f"  Total orders:          {len(rows)}")
    print(f"  Credentials received:  {received_count}")
    print(f"  Fuzzy matched:         {len(fuzzy_matches)}")
    print(f"  Waiting on Pax8:       {len(waiting)}")
    print(f"{'='*60}")

    if fuzzy_matches:
        print(f"\nFuzzy matches ({len(fuzzy_matches)}):")
        for ordered_name, cred_name, score in fuzzy_matches:
            print(f"  {ordered_name}")
            print(f"    -> {cred_name} ({score:.0%})")

    if waiting:
        print(f"\nStill waiting for credentials ({len(waiting)}):")
        for name in sorted(waiting):
            print(f"  - {name}")

    print(f"\nMaster CSV saved to: {MASTER_CSV}")

    return MASTER_CSV


def main():
    """Main function."""
    import argparse

    parser = argparse.ArgumentParser(description='Gmail reader for M365 credentials from Pax8')
    parser.add_argument('--credentials', '-c', action='store_true',
                        help='Extract M365 credentials from Pax8 emails')
    parser.add_argument('--save', '-s', action='store_true',
                        help='Save credentials to JSON file (use with --credentials)')
    parser.add_argument('--master', action='store_true',
                        help='Build master CSV mapping credentials to provisioned companies')
    parser.add_argument('--sync', action='store_true',
                        help='Sync active companies from Pax8 API before building master')
    parser.add_argument('--max', '-m', type=int, default=100,
                        help='Maximum number of emails to search (default: 100)')
    parser.add_argument('--list', '-l', action='store_true',
                        help='List recent emails')
    parser.add_argument('--read', '-r', type=int,
                        help='Read email by index (1-based)')

    args = parser.parse_args()

    # Handle sync first (doesn't need Gmail)
    if args.sync:
        sync_active_companies_from_pax8()
        if not args.master and not args.credentials:
            return

    print("Connecting to Gmail API...")
    service = get_gmail_service()

    if not service:
        return

    print("Connected successfully!")

    if args.master:
        # Build master CSV
        print(f"\nSearching for Pax8 credential emails (max {args.max})...")
        credentials_list = get_pax8_credential_emails(service, max_results=args.max)
        print(f"Found {len(credentials_list)} credentials")
        build_master_csv(credentials_list)

    elif args.credentials:
        # Extract credentials from Pax8 emails
        print(f"\nSearching for Pax8 credential emails (max {args.max})...")
        credentials_list = get_pax8_credential_emails(service, max_results=args.max)
        print_credentials_table(credentials_list)

        if args.save and credentials_list:
            save_credentials_to_file(credentials_list)

    elif args.read:
        read_email_by_index(service, args.read)

    elif args.list:
        list_recent_emails(service, max_results=20)

    else:
        # Default: show help
        parser.print_help()
        print("\nExamples:")
        print("  python3 gmail_reader.py --master             # Build master CSV with credentials")
        print("  python3 gmail_reader.py --credentials        # Extract and display credentials")
        print("  python3 gmail_reader.py --credentials --save # Extract and save to file")
        print("  python3 gmail_reader.py --list               # List recent emails")
        print("  python3 gmail_reader.py --read 3             # Read email #3")


if __name__ == "__main__":
    main()
