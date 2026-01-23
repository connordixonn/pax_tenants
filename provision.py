#!/usr/bin/env python3
"""
Unified M365 Tenant Provisioning Script

Usage:
    python3 provision.py --count 10       # Process 10 accounts
    python3 provision.py -n 5             # Process 5 accounts
    python3 provision.py --count 10 --dry-run   # Transform only, no orders
    python3 provision.py --count 10 --test      # Use Pax8 test mode (mock orders)

Combines:
  1. Data transformation from source CSV (Google Places lookup, AI verification)
  2. Pax8 company/contact creation
  3. M365 Business Basic (no Teams) ordering
"""

import argparse
import csv
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta


# =============================================================================
# Configuration
# =============================================================================

def load_env():
    """Load .env file if it exists"""
    env_path = os.path.join(os.path.dirname(__file__), '.env')
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    os.environ[key] = value

load_env()

# File paths
TRACKING_FILE = "processed_rows.csv"
SOURCE_FILE = "Gmail Set Up - Business Info-v3.csv"
OUTPUT_FOLDER = "output/batches"
SUBSCRIPTIONS_FOLDER = "output/subscriptions"

# API Keys
GOOGLE_PLACES_API_KEY = os.environ.get('GOOGLE_PLACES_API_KEY', '')
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY', '')
PAX8_CLIENT_ID = os.environ.get('PAX8_CLIENT_ID', '')
PAX8_CLIENT_SECRET = os.environ.get('PAX8_CLIENT_SECRET', '')
PAX8_MPN_ID = os.environ.get('PAX8_MPN_ID', '')
PAX8_ADMIN_EMAIL = os.environ.get('PAX8_ADMIN_EMAIL', '')

# Pax8 API
PAX8_BASE_URL = "https://api.pax8.com/v1"
PAX8_AUTH_URL = "https://login.pax8.com/oauth/token"

# Product: Microsoft 365 Business Basic (no Teams) [NCE]
PRODUCT_ID = "7b7b28cf-ec28-4955-a845-643b7dfd00af"
PRODUCT_NAME = "Microsoft 365 Business Basic (no Teams) [NCE]"

# Partner contact (Admin/Billing/Technical for all companies)
PARTNER_CONTACT = {
    'first_name': 'Conrad',
    'last_name': 'Niedzielski',
    'email': 'conrad@digitalpathwayllc.com',
    'phone': '(252) 814-7779'
}

# Concurrency
MAX_WORKERS = 5


# =============================================================================
# AI Business Verification
# =============================================================================

def verify_business_with_ai(business_name, city=None, state=None, website=None):
    """Use Claude to verify if a business is suitable (not a chain/franchise)."""
    if not ANTHROPIC_API_KEY:
        print("(no AI key, skipping verification)", end=' ')
        return True, "no API key"

    location = f"{city}, {state}" if city and state else "unknown location"
    website_info = f", website: {website}" if website else ""

    prompt = f"""Your job is to REJECT businesses that are chains, franchises, or large corporations. When in doubt, REJECT.

Business: "{business_name}"
Location: {location}{website_info}

REJECT (valid=false) if ANY of these apply:
- The business name matches or contains a nationally recognized brand
- The domain belongs to a national/corporate website
- It's a franchise location of any chain
- It's a government entity or public institution
- You recognize the brand name as having multiple locations nationwide

ONLY approve (valid=true) if you are CONFIDENT this is a truly independent local business with no corporate affiliation.

Respond with ONLY: {{"valid": true/false, "reason": "brief explanation"}}"""

    try:
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json"
        }
        data = {
            "model": "claude-opus-4-5-20251101",
            "max_tokens": 16000,
            "thinking": {
                "type": "enabled",
                "budget_tokens": 10000
            },
            "messages": [{"role": "user", "content": prompt}]
        }

        req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8'), headers=headers)
        with urllib.request.urlopen(req, timeout=60) as response:
            result = json.loads(response.read().decode('utf-8'))

        content_blocks = result.get('content', [])
        text_content = None
        for block in content_blocks:
            if block.get('type') == 'text':
                text_content = block.get('text', '{}')
                break

        if not text_content:
            return True, "no response from AI"

        text_content = text_content.strip().strip('`').strip()
        if text_content.startswith('json'):
            text_content = text_content[4:].strip()

        parsed = json.loads(text_content)
        return parsed.get('valid', True), parsed.get('reason', 'unknown')

    except Exception as e:
        return True, f"verification error: {str(e)[:50]}"


def is_chain_or_franchise(business_name, city=None, state=None, website=None):
    """Check if a business is a chain/franchise that should be skipped"""
    is_valid, reason = verify_business_with_ai(business_name, city, state, website)
    if not is_valid:
        return True, reason
    return False, None


# =============================================================================
# Google Places Lookup
# =============================================================================

def normalize_business_name(name):
    """Normalize business name for comparison"""
    name = name.lower().strip()
    for suffix in [' llc', ' inc', ' corp', ' co', ' company', ' services', ' service',
                   ' center', ' centre', ' group', ' associates', ' & associates']:
        name = name.replace(suffix, '')
    name = re.sub(r'[^\w\s]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def names_match(input_name, found_name):
    """Check if business names are loosely similar"""
    input_normalized = normalize_business_name(input_name)
    found_normalized = normalize_business_name(found_name)

    if input_normalized == found_normalized:
        return True

    input_words = set(input_normalized.split())
    found_words = set(found_normalized.split())
    common_words = {'the', 'a', 'an', 'and', 'of', 'in', 'at', 'on', 'for'}
    input_words = input_words - common_words
    found_words = found_words - common_words

    if not input_words:
        return False

    overlap = input_words & found_words
    return len(overlap) >= 1


def parse_address_components(components):
    """Parse Google Places address components"""
    address = {
        'street_number': '', 'route': '', 'city': '',
        'state': '', 'postal_code': '', 'country': 'US'
    }

    for component in components:
        types = component.get('types', [])
        value = component.get('long_name', '')
        short_value = component.get('short_name', '')

        if 'street_number' in types:
            address['street_number'] = value
        elif 'route' in types:
            address['route'] = value
        elif 'locality' in types:
            address['city'] = value
        elif 'administrative_area_level_1' in types:
            address['state'] = short_value
        elif 'postal_code' in types:
            address['postal_code'] = value
        elif 'country' in types:
            address['country'] = short_value

    if address['street_number'] and address['route']:
        address['address1'] = f"{address['street_number']} {address['route']}"
    elif address['route']:
        address['address1'] = address['route']
    else:
        address['address1'] = ''

    return address


def expand_street_abbreviations(address):
    """Expand common street abbreviations for Microsoft validation"""
    patterns = [
        (r'\bAve\b', 'Avenue'), (r'\bSt\b', 'Street'), (r'\bBlvd\b', 'Boulevard'),
        (r'\bDr\b', 'Drive'), (r'\bRd\b', 'Road'), (r'\bLn\b', 'Lane'),
        (r'\bCt\b', 'Court'), (r'\bCir\b', 'Circle'), (r'\bPl\b', 'Place'),
        (r'\bPkwy\b', 'Parkway'), (r'\bHwy\b', 'Highway'),
        (r'\bN\b', 'North'), (r'\bS\b', 'South'), (r'\bE\b', 'East'), (r'\bW\b', 'West'),
        (r'\bNE\b', 'Northeast'), (r'\bNW\b', 'Northwest'),
        (r'\bSE\b', 'Southeast'), (r'\bSW\b', 'Southwest'),
    ]
    result = address
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, result)
    return result


def find_business_info(business_name, city, state):
    """Find business info using Google Places API.
    Always returns full data (name, address, website) so caller can decide what to use."""
    if not GOOGLE_PLACES_API_KEY:
        return None

    try:
        query = f"{business_name} {city} {state} USA"
        encoded_query = urllib.parse.quote_plus(query)
        search_url = f"https://maps.googleapis.com/maps/api/place/textsearch/json?query={encoded_query}&key={GOOGLE_PLACES_API_KEY}"

        req = urllib.request.Request(search_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode('utf-8'))

        if data.get('status') != 'OK' or not data.get('results'):
            return None

        first_result = data['results'][0]
        place_id = first_result['place_id']
        found_name = first_result.get('name', '')

        # Check name match but don't return early
        name_matches = names_match(business_name, found_name)
        if not name_matches:
            print(f"(found: '{found_name}')", end=' ')

        # Always get full details
        fields = "website,formatted_phone_number,address_components,formatted_address"
        details_url = f"https://maps.googleapis.com/maps/api/place/details/json?place_id={place_id}&fields={fields}&key={GOOGLE_PLACES_API_KEY}"

        req = urllib.request.Request(details_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            details = json.loads(response.read().decode('utf-8'))

        if details.get('status') == 'OK':
            result = details.get('result', {})
            website = result.get('website')
            phone = result.get('formatted_phone_number')

            if website:
                website = re.sub(r'\?utm_.*$', '', website)
                if any(x in website.lower() for x in ['facebook.com', 'instagram.com', 'twitter.com']):
                    website = None

            address_info = parse_address_components(result.get('address_components', []))
            address_info['formatted_address'] = result.get('formatted_address', '')

            found_country = address_info.get('country', '').upper()

            # Reject non-US businesses entirely
            if found_country not in ['US', 'USA']:
                return None

            # Return everything - let caller decide what to use
            return {
                'website': website,
                'phone': phone,
                'address': address_info,
                'found_name': found_name,
                'name_matches': name_matches
            }

        return None

    except Exception as e:
        print(f"✗ API Error: {str(e)[:40]}")
        return None


# =============================================================================
# Pax8 API Client
# =============================================================================

class Pax8Client:
    def __init__(self):
        self.access_token = None

    def _normalize_company_name(self, name):
        if not name:
            return ''
        name = name.lower().strip()
        name = re.sub(r'[^\w\s]', '', name)
        name = re.sub(r'\s+', ' ', name).strip()
        for suffix in [' llc', ' inc', ' corp', ' co', ' company', ' services', ' service',
                       ' center', ' centre', ' group', ' associates', ' & associates']:
            if name.endswith(suffix):
                name = name[:-len(suffix)].strip()
        return name

    def authenticate(self):
        if not PAX8_CLIENT_ID or not PAX8_CLIENT_SECRET:
            raise Exception("Missing PAX8_CLIENT_ID or PAX8_CLIENT_SECRET in .env")

        data = urllib.parse.urlencode({
            'grant_type': 'client_credentials',
            'client_id': PAX8_CLIENT_ID,
            'client_secret': PAX8_CLIENT_SECRET,
            'audience': 'api://p8p.client'
        }).encode('utf-8')

        req = urllib.request.Request(PAX8_AUTH_URL, data=data, method='POST')
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')

        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                result = json.loads(response.read().decode('utf-8'))
                self.access_token = result['access_token']
                return True
        except Exception as e:
            print(f"✗ Pax8 auth failed: {e}")
            return False

    def _request_curl(self, method, url, data=None):
        cmd = ['curl', '-s', '-w', '\\n%{http_code}', '-X', method,
               '--resolve', 'api.pax8.com:443:151.101.129.91',
               url,
               '-H', f'Authorization: Bearer {self.access_token}',
               '-H', 'Content-Type: application/json']
        if data:
            cmd.extend(['-d', json.dumps(data)])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0 and result.stdout:
                lines = result.stdout.strip().rsplit('\n', 1)
                body = lines[0] if len(lines) > 1 else result.stdout
                status_code = int(lines[-1]) if len(lines) > 1 else 200
                if status_code >= 400:
                    return None
                if body:
                    return json.loads(body)
            return None
        except Exception:
            return None

    def _request(self, method, endpoint, data=None, params=None):
        if not self.access_token:
            self.authenticate()

        url = f"{PAX8_BASE_URL}{endpoint}"
        if params:
            url += '?' + urllib.parse.urlencode(params)

        req = urllib.request.Request(url, method=method)
        req.add_header('Authorization', f'Bearer {self.access_token}')
        req.add_header('Content-Type', 'application/json')

        if data:
            req.data = json.dumps(data).encode('utf-8')

        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            error_body = e.read().decode('utf-8')
            print(f"\n      ✗ API Error {e.code}: {error_body[:200]}")
            return None
        except urllib.error.URLError:
            return self._request_curl(method, url, data)

    def find_company_by_name(self, name):
        target = self._normalize_company_name(name)
        if not target:
            return None

        page = 0
        while True:
            result = self._request('GET', '/companies', params={'page': page, 'size': 100})
            if not result:
                break
            for company in result.get('content', []) or []:
                if self._normalize_company_name(company.get('name', '')) == target:
                    return company.get('id')
            page_info = result.get('page', {}) or {}
            if page >= page_info.get('totalPages', 1) - 1:
                break
            page += 1
        return None

    def create_company(self, company_data):
        existing_id = self.find_company_by_name(company_data['name'])
        if existing_id:
            return existing_id, True

        payload = {
            "name": company_data['name'],
            "address": {
                "street": company_data['address1'],
                "street2": company_data.get('address2', ''),
                "city": company_data['city'],
                "stateOrProvince": company_data['state'],
                "postalCode": company_data['postal_code'],
                "country": company_data['country']
            },
            "phone": company_data['phone'],
            "website": company_data['url'],
            "billOnBehalfOfEnabled": False,
            "selfServiceAllowed": False,
            "orderApprovalRequired": False
        }

        result = self._request('POST', '/companies', data=payload)
        if result:
            return result.get('id'), False
        return None, False

    def get_contacts(self, company_id):
        result = self._request('GET', f'/companies/{company_id}/contacts')
        if result and result.get('content'):
            return result['content']
        return []

    def create_contact(self, company_id, contact_data, contact_types=None):
        """Create a contact for a company. If contact_types is None, creates without types."""
        payload = {
            "firstName": contact_data['first_name'],
            "lastName": contact_data['last_name'],
            "email": contact_data['email'],
            "phone": contact_data.get('phone', '555-555-5555'),  # Phone is required
        }

        if contact_types:
            payload["types"] = [{"type": t, "primary": True} for t in contact_types]

        result = self._request('POST', f'/companies/{company_id}/contacts', data=payload)
        if result:
            return result.get('id'), False
        return None, False

    def find_contact_by_email(self, company_id, email):
        """Check if a contact with this email already exists"""
        contacts = self.get_contacts(company_id)
        for c in contacts:
            if c.get('email', '').lower() == email.lower():
                return c.get('id')
        return None

    def get_commitment_id(self, product_id, term="Monthly"):
        result = self._request('GET', f'/products/{product_id}/dependencies')
        if result and result.get('commitmentDependencies'):
            for dep in result['commitmentDependencies']:
                if dep.get('term') == term:
                    return dep.get('id')
        return None

    def has_active_subscription(self, company_id, product_id):
        result = self._request('GET', '/subscriptions', params={'companyId': company_id})
        if result and result.get('content'):
            for sub in result['content']:
                if sub.get('productId') == product_id and sub.get('status') in ['Active', 'Pending']:
                    return True, sub.get('id')
        return False, None

    def create_order(self, company_id, product_id, company_data, mpn_id, is_mock=False):
        commitment_id = self.get_commitment_id(product_id, "Monthly")
        if not commitment_id:
            return None

        base_name = ''.join(c for c in company_data['name'].lower() if c.isalnum())[:14]
        tenant_domain = f"{base_name}{''.join(random.choices('0123456789', k=5))}"

        start_date = datetime.now()
        end_date = start_date + timedelta(days=30)

        creds_email = PAX8_ADMIN_EMAIL if PAX8_ADMIN_EMAIL else company_data['contact_email']
        creds_first = "Conrad" if PAX8_ADMIN_EMAIL else company_data['contact_first_name']
        creds_last = "Dixon" if PAX8_ADMIN_EMAIL else company_data['contact_last_name']

        provisioning_details = [
            {"key": "msCustExists", "values": ["No, the customer does not have a Microsoft account"]},
            {"key": "msDomain", "values": [tenant_domain]},
            {"key": "msMPNidval", "values": [mpn_id]},
            {"key": "mca2020FirstName", "values": [creds_first]},
            {"key": "mca2020LastName", "values": [creds_last]},
            {"key": "mca2020Email", "values": [creds_email]},
            {"key": "msftContactFirstName", "values": [creds_first]},
            {"key": "msftContactLastName", "values": [creds_last]},
            {"key": "msftContactEmail", "values": [creds_email]},
            {"key": "microsoftCancelPolicyAcknowledgement", "values": [
                "I understand, and acknowledge that I will have a 7 calendar day window to cancel my subscription, or make quantity decrements before I am no longer able to make these changes. Once a subscription is locked, I will be required fulfill my elected commitment term of my subscription."
            ]}
        ]

        payload = {
            "companyId": company_id,
            "lineItems": [{
                "productId": product_id,
                "quantity": 1,
                "billingTerm": "Monthly",
                "commitmentTermId": commitment_id,
                "provisioningDetails": provisioning_details
            }]
        }

        endpoint = '/orders' + ('?isMock=true' if is_mock else '')
        result = self._request('POST', endpoint, data=payload)

        if result:
            return {
                "order_id": result.get('id'),
                "subscription_id": result.get('lineItems', [{}])[0].get('subscriptionId'),
                "tenant_domain": f"{tenant_domain}.onmicrosoft.com",
                "start_date": start_date.strftime("%Y-%m-%d"),
                "end_date": end_date.strftime("%Y-%m-%d"),
                "cancellation_window_end": (start_date + timedelta(days=7)).strftime("%Y-%m-%d"),
                "api_response": result
            }
        return None


# =============================================================================
# Tracking
# =============================================================================

def get_processed_rows():
    if not os.path.exists(TRACKING_FILE):
        return set()
    processed = set()
    with open(TRACKING_FILE, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            processed.add(int(row['source_row_number']))
    return processed


def initialize_tracking_file():
    if not os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, 'w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['source_row_number', 'business_name', 'batch_number', 'timestamp', 'status'])


def add_to_tracking(rows_data, batch_number, status='success'):
    with open(TRACKING_FILE, 'a', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        timestamp = datetime.now().isoformat()
        for row_num, business_name in rows_data:
            writer.writerow([row_num, business_name, batch_number, timestamp, status])


def get_next_batch_number():
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)
    batch = 1
    while os.path.exists(os.path.join(OUTPUT_FOLDER, f"companyUpload_{batch}.csv")):
        batch += 1
    return batch


def generate_phone():
    return f"{random.randint(200, 999)}-{random.randint(200, 999)}-{random.randint(1000, 9999)}"


# =============================================================================
# Main Pipeline
# =============================================================================

def transform_businesses(num_rows):
    """Transform source CSV rows into validated business data"""
    initialize_tracking_file()
    processed_rows = get_processed_rows()
    batch_number = get_next_batch_number()

    print(f"\n{'='*60}")
    print(f"  Step 1: Finding & Validating Businesses")
    print(f"{'='*60}")
    print(f"  Source: {SOURCE_FILE}")
    print(f"  Already processed: {len(processed_rows)} rows")
    print(f"  Batch: #{batch_number}")
    print(f"  Workers: {MAX_WORKERS} parallel")
    print()

    # Load all unprocessed candidates from CSV
    all_candidates = []
    with open(SOURCE_FILE, 'r', encoding='utf-8') as infile:
        reader = csv.DictReader(infile)
        current_row = 0
        for row in reader:
            current_row += 1
            if current_row in processed_rows:
                continue
            if not row.get('Business Name', '').strip():
                continue
            all_candidates.append((current_row, row))

    def validate_candidate(item):
        """Validate a single business candidate - returns (row_num, pax8_row) or None"""
        row_num, row = item
        business_name = row.get('Business Name', '').strip()
        city = row.get('City', '').strip()
        state = row.get('State', '').strip()

        biz_info = find_business_info(business_name, city, state)
        if not biz_info:
            return None, "Not found"

        domain = biz_info.get('website')
        validated_address = biz_info.get('address', {})
        found_name = biz_info.get('found_name', business_name)

        if not (domain and validated_address and validated_address.get('address1')):
            return None, "No website/address"

        # Use the Google-found business name
        if found_name and found_name != business_name:
            business_name = found_name

        is_chain, chain_reason = is_chain_or_franchise(business_name, city, state, domain)
        if is_chain:
            return None, f"Chain: {chain_reason[:50]}"

        pax8_row = {
            'name': business_name,
            'address1': expand_street_abbreviations(validated_address['address1']),
            'address2': '',
            'city': validated_address.get('city') or city,
            'state': validated_address.get('state') or state,
            'postal_code': validated_address.get('postal_code') or row.get('Zipcode', '').strip(),
            'country': validated_address.get('country') or 'US',
            'phone': generate_phone(),
            'url': domain,
            'contact_first_name': row.get('First Name', '').strip(),
            'contact_last_name': row.get('Last Name', '').strip(),
            'contact_email': row.get('Gmail Account', '').strip()
        }
        return (row_num, pax8_row), None

    rows_to_write = []
    tracking_data = []
    failed_tracking = []
    candidate_idx = 0

    # Process in batches until we have enough valid businesses
    while len(rows_to_write) < num_rows and candidate_idx < len(all_candidates):
        # Get next batch of candidates
        batch_size = MAX_WORKERS * 3
        batch = all_candidates[candidate_idx:candidate_idx + batch_size]
        candidate_idx += batch_size

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(validate_candidate, c): c for c in batch}

            for future in as_completed(futures):
                candidate = futures[future]
                row_num, row = candidate
                business_name = row.get('Business Name', '').strip()

                result, error = future.result()

                print(f"  [{len(rows_to_write)}/{num_rows}] {business_name}")
                if error:
                    print(f"      ⏭ {error}")
                    failed_tracking.append((row_num, business_name))
                else:
                    row_num, pax8_row = result
                    print(f"      ✓ {pax8_row['url']}")
                    rows_to_write.append(pax8_row)
                    tracking_data.append((row_num, pax8_row['name']))

                # Stop if we have enough
                if len(rows_to_write) >= num_rows:
                    break

    # Track failed rows so we don't check them again
    if failed_tracking:
        add_to_tracking(failed_tracking, 0, status='skipped')

    if not rows_to_write:
        print("\n⚠️  No valid businesses found")
        return None, []

    # Trim to exact count requested
    rows_to_write = rows_to_write[:num_rows]
    tracking_data = tracking_data[:num_rows]

    # Save batch CSV
    output_file = os.path.join(OUTPUT_FOLDER, f"companyUpload_{batch_number}.csv")
    fieldnames = ['name', 'address1', 'address2', 'city', 'state', 'postal_code',
                  'country', 'fax', 'phone', 'url', 'number_of_employees',
                  'contact_first_name', 'contact_last_name', 'contact_phoneNumber',
                  'contact_fax', 'contact_email']

    with open(output_file, 'w', encoding='utf-8', newline='') as outfile:
        writer = csv.DictWriter(outfile, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows_to_write)

    add_to_tracking(tracking_data, batch_number)

    print(f"\n✓ Found {len(rows_to_write)} valid businesses")
    return batch_number, rows_to_write


def provision_tenants(companies, test_mode=False):
    """Create Pax8 companies, contacts, and M365 orders"""
    print(f"\n{'='*60}")
    print(f"  Step 2: Provisioning M365 Tenants")
    print(f"{'='*60}")
    print(f"  Product: {PRODUCT_NAME}")
    print(f"  Mode: {'TEST (no real orders)' if test_mode else 'LIVE'}")
    print(f"  Workers: {MAX_WORKERS} parallel")
    print()

    if not PAX8_CLIENT_ID or not PAX8_CLIENT_SECRET:
        print("✗ Missing Pax8 credentials in .env")
        return []

    if not PAX8_MPN_ID:
        print("✗ Missing PAX8_MPN_ID in .env")
        return []

    client = Pax8Client()
    if not client.authenticate():
        return []

    print(f"✓ Authenticated with Pax8")
    print()

    def provision_single(company):
        """Provision a single company - returns result dict"""
        company_id, existed = client.create_company(company)
        if not company_id:
            return {'company': company['name'], 'status': 'Failed', 'error': 'Company creation'}

        # Create business contact (no admin roles)
        biz_contact_data = {
            'first_name': company['contact_first_name'],
            'last_name': company['contact_last_name'],
            'email': company['contact_email'],
            'phone': company.get('phone', '555-555-5555')
        }
        existing_biz = client.find_contact_by_email(company_id, biz_contact_data['email'])
        if not existing_biz:
            biz_contact_id, _ = client.create_contact(company_id, biz_contact_data, contact_types=None)
            if not biz_contact_id:
                return {'company': company['name'], 'status': 'Failed', 'error': 'Business contact creation'}

        # Create partner contact (Admin/Billing/Technical)
        existing_partner = client.find_contact_by_email(company_id, PARTNER_CONTACT['email'])
        if existing_partner:
            contact_id = existing_partner
        else:
            contact_id, _ = client.create_contact(company_id, PARTNER_CONTACT, contact_types=["Admin", "Billing", "Technical"])
            if not contact_id:
                return {'company': company['name'], 'status': 'Failed', 'error': 'Partner contact creation'}

        has_sub, existing_sub_id = client.has_active_subscription(company_id, PRODUCT_ID)
        if has_sub:
            return {'company': company['name'], 'status': 'Skipped', 'error': 'Has subscription'}

        order_result = client.create_order(company_id, PRODUCT_ID, company, PAX8_MPN_ID, is_mock=test_mode)
        if not order_result:
            return {'company': company['name'], 'status': 'Failed', 'error': 'Order failed'}

        return {
            'status': 'Success',
            'company_name': company['name'],
            'company_id': company_id,
            'contact_id': contact_id,
            'tenant_domain': order_result['tenant_domain'],
            'order_id': order_result['order_id'],
            'start_date': order_result['start_date'],
            'end_date': order_result['end_date'],
            'cancellation_window_end': order_result['cancellation_window_end']
        }

    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(provision_single, c): c for c in companies}

        for future in as_completed(futures):
            company = futures[future]
            result = future.result()

            status_icon = "✓" if result.get('status') == 'Success' else "⏭" if result.get('status') == 'Skipped' else "✗"
            detail = result.get('tenant_domain') or result.get('error', '')
            print(f"  {status_icon} {company['name']}: {detail}")

            results.append(result)

    return results


def save_results(results):
    """Save results to JSON and CSV"""
    os.makedirs(SUBSCRIPTIONS_FOLDER, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')

    json_file = os.path.join(SUBSCRIPTIONS_FOLDER, f"subscriptions_{timestamp}.json")
    with open(json_file, 'w') as f:
        json.dump(results, f, indent=2)

    successful = [r for r in results if r.get('status') == 'Success']
    if successful:
        csv_file = os.path.join(SUBSCRIPTIONS_FOLDER, f"subscriptions_{timestamp}.csv")
        with open(csv_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=successful[0].keys())
            writer.writeheader()
            writer.writerows(successful)

    return json_file


def main():
    parser = argparse.ArgumentParser(
        description='Provision M365 Business Basic tenants via Pax8',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 provision.py --count 10         # Process 10 accounts
  python3 provision.py -n 5               # Process 5 accounts
  python3 provision.py -n 10 --dry-run    # Transform only, no orders
  python3 provision.py -n 10 --test       # Use Pax8 test mode
        """
    )
    parser.add_argument('-n', '--count', type=int, required=True,
                        help='Number of accounts to process')
    parser.add_argument('--dry-run', action='store_true',
                        help='Only transform data, skip Pax8 provisioning')
    parser.add_argument('--test', action='store_true',
                        help='Use Pax8 test mode (mock orders)')

    args = parser.parse_args()

    print()
    print("=" * 60)
    print("  M365 Tenant Provisioning")
    print("=" * 60)
    print(f"  Requested: {args.count} accounts")
    if args.dry_run:
        print("  Mode: DRY RUN (transform only)")
    elif args.test:
        print("  Mode: TEST (mock orders)")
    else:
        print("  Mode: LIVE")

    # Step 1: Transform
    batch_number, companies = transform_businesses(args.count)

    if not companies:
        print("\n✗ No businesses to process")
        return

    # Step 2: Provision (unless dry-run)
    if args.dry_run:
        print(f"\n✓ Dry run complete. Batch saved to output/batches/companyUpload_{batch_number}.csv")
        return

    results = provision_tenants(companies, test_mode=args.test)

    # Summary
    print(f"\n{'='*60}")
    print("  Summary")
    print(f"{'='*60}")

    success = sum(1 for r in results if r.get('status') == 'Success')
    skipped = sum(1 for r in results if r.get('status') == 'Skipped')
    failed = len(results) - success - skipped

    print(f"  Total: {len(results)}")
    print(f"  Success: {success}")
    print(f"  Skipped: {skipped}")
    print(f"  Failed: {failed}")

    if results:
        json_file = save_results(results)
        print(f"\n  Results: {json_file}")

    print("\n✓ Done!")


if __name__ == "__main__":
    main()
