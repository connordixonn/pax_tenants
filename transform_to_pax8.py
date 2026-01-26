#!/usr/bin/env python3
"""
Transform Gmail Set Up CSV to Pax8 upload format
- Processes batches of rows without reusing data
- Tracks processed rows in processed_rows.csv
- Creates incrementing output files: companyUpload_1.csv, companyUpload_2.csv, etc.
"""

import csv
import random
import os
import re
import time
import json
import urllib.parse
import urllib.request
from datetime import datetime

# Load .env file if it exists
def load_env():
    env_path = os.path.join(os.path.dirname(__file__), '.env')
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    os.environ[key] = value

load_env()

TRACKING_FILE = "processed_rows.csv"
SOURCE_FILE = "Gmail Set Up - Business Info-v3.csv"
OUTPUT_FOLDER = "output/batches"
GOOGLE_PLACES_API_KEY = os.environ.get('GOOGLE_PLACES_API_KEY', '')
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY', '')


def verify_business_with_ai(business_name, city=None, state=None, website=None):
    """
    Use Claude Opus 4.5 with extended thinking to verify if a business is suitable.
    Returns (is_valid, reason) - is_valid=True means it's a legitimate small business.
    """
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

        # Parse the response - find the text block (not thinking block)
        content_blocks = result.get('content', [])
        text_content = None
        for block in content_blocks:
            if block.get('type') == 'text':
                text_content = block.get('text', '{}')
                break

        if not text_content:
            return True, "no response from AI"

        # Clean up any markdown formatting
        text_content = text_content.strip().strip('`').strip()
        if text_content.startswith('json'):
            text_content = text_content[4:].strip()

        parsed = json.loads(text_content)
        is_valid = parsed.get('valid', True)
        reason = parsed.get('reason', 'unknown')

        return is_valid, reason

    except Exception as e:
        # On error, default to allowing (don't block due to API issues)
        return True, f"verification error: {str(e)[:50]}"


def is_chain_or_franchise(business_name, city=None, state=None, website=None):
    """Use AI to check if a business is a chain/franchise that should be skipped"""
    is_valid, reason = verify_business_with_ai(business_name, city, state, website)

    if not is_valid:
        return True, reason  # It's a chain, should skip

    return False, None  # It's a valid small business

def generate_phone():
    """Generate a placeholder US phone number in format XXX-XXX-XXXX"""
    area_code = random.randint(200, 999)
    exchange = random.randint(200, 999)
    number = random.randint(1000, 9999)
    return f"{area_code}-{exchange}-{number}"


def expand_street_abbreviations(address):
    """Expand common street abbreviations to full names for Microsoft validation"""
    # Use regex for precise word boundary matching
    import re

    # Patterns: (abbreviation, full) - will be matched at word boundaries
    patterns = [
        (r'\bAve\b', 'Avenue'),
        (r'\bSt\b', 'Street'),
        (r'\bBlvd\b', 'Boulevard'),
        (r'\bDr\b', 'Drive'),
        (r'\bRd\b', 'Road'),
        (r'\bLn\b', 'Lane'),
        (r'\bCt\b', 'Court'),
        (r'\bCir\b', 'Circle'),
        (r'\bPl\b', 'Place'),
        (r'\bPkwy\b', 'Parkway'),
        (r'\bHwy\b', 'Highway'),
        (r'\bN\b', 'North'),
        (r'\bS\b', 'South'),
        (r'\bE\b', 'East'),
        (r'\bW\b', 'West'),
        (r'\bNE\b', 'Northeast'),
        (r'\bNW\b', 'Northwest'),
        (r'\bSE\b', 'Southeast'),
        (r'\bSW\b', 'Southwest'),
    ]

    result = address
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, result)

    return result

def normalize_business_name(name):
    """Normalize business name for comparison - lowercase, remove common suffixes"""
    name = name.lower().strip()
    # Remove common business suffixes
    for suffix in [' llc', ' inc', ' corp', ' co', ' company', ' services', ' service',
                   ' center', ' centre', ' group', ' associates', ' & associates']:
        name = name.replace(suffix, '')
    # Remove punctuation and extra spaces
    name = re.sub(r'[^\w\s]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def names_match(input_name, found_name):
    """
    Check if business names are loosely similar.
    Very permissive - accept if ANY meaningful word overlaps.
    We'll use Google's data (name + address) if they're in the right location.
    """
    input_normalized = normalize_business_name(input_name)
    found_normalized = normalize_business_name(found_name)

    # Exact match after normalization
    if input_normalized == found_normalized:
        return True

    # Check if ANY key words from input appear in found name
    input_words = set(input_normalized.split())
    found_words = set(found_normalized.split())

    # Remove common words that don't help matching
    common_words = {'the', 'a', 'an', 'and', 'of', 'in', 'at', 'on', 'for'}
    input_words = input_words - common_words
    found_words = found_words - common_words

    if not input_words:
        return False

    # Accept if ANY meaningful word matches
    overlap = input_words & found_words
    return len(overlap) >= 1


def find_business_info(business_name, city, state, original_address=None):
    """
    Find business website, phone, and validated address using Google Places API
    Returns dict with 'website', 'phone', and address fields, or None if not found
    Validates that the found business is in the expected state/country AND name matches
    """
    if not GOOGLE_PLACES_API_KEY:
        return None

    try:
        # Step 1: Find the place using Text Search with more specific query
        query = f"{business_name} {city} {state} USA"
        encoded_query = urllib.parse.quote_plus(query)
        search_url = f"https://maps.googleapis.com/maps/api/place/textsearch/json?query={encoded_query}&key={GOOGLE_PLACES_API_KEY}"

        req = urllib.request.Request(search_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode('utf-8'))

        if data.get('status') != 'OK' or not data.get('results'):
            return None

        # Get the first result's place_id and name
        first_result = data['results'][0]
        place_id = first_result['place_id']
        found_name = first_result.get('name', '')

        # VALIDATE: Check if the found business name matches input
        if not names_match(business_name, found_name):
            print(f"(name mismatch: '{found_name}')", end=' ')
            return {'website': None, 'phone': None, 'address': None, 'name_mismatch': True, 'found_name': found_name}

        # Step 2: Get place details including website, phone, AND validated address
        fields = "website,formatted_phone_number,address_components,formatted_address"
        details_url = f"https://maps.googleapis.com/maps/api/place/details/json?place_id={place_id}&fields={fields}&key={GOOGLE_PLACES_API_KEY}"

        req = urllib.request.Request(details_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            details = json.loads(response.read().decode('utf-8'))

        if details.get('status') == 'OK':
            result = details.get('result', {})
            website = result.get('website')
            phone = result.get('formatted_phone_number')

            # Clean up website URL (remove tracking params)
            if website:
                website = re.sub(r'\?utm_.*$', '', website)
                # Skip social media links
                if any(x in website.lower() for x in ['facebook.com', 'instagram.com', 'twitter.com']):
                    website = None

            # Parse validated address components
            address_info = parse_address_components(result.get('address_components', []))
            address_info['formatted_address'] = result.get('formatted_address', '')

            # VALIDATE: Check the found address is in the expected state and country
            found_state = address_info.get('state', '').upper()
            found_country = address_info.get('country', '').upper()
            expected_state = state.upper()

            # Must be in US
            if found_country not in ['US', 'USA']:
                return {'website': website, 'phone': phone, 'address': None, 'location_mismatch': True}

            # Must be in expected state (or nearby - allow some flexibility)
            if found_state != expected_state:
                return {'website': website, 'phone': phone, 'address': None, 'location_mismatch': True}

            return {
                'website': website,
                'phone': phone,
                'address': address_info,
                'location_mismatch': False,
                'found_name': found_name  # Return Google's business name
            }

        return None

    except Exception as e:
        print(f"✗ API Error: {str(e)[:40]}")
        return None


def parse_address_components(components):
    """
    Parse Google Places address_components into Pax8-friendly format
    Returns dict with street_number, route, city, state, postal_code, country
    """
    address = {
        'street_number': '',
        'route': '',
        'city': '',
        'state': '',
        'postal_code': '',
        'country': 'US'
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
            address['state'] = short_value  # Use abbreviation (e.g., "CO" not "Colorado")
        elif 'postal_code' in types:
            address['postal_code'] = value
        elif 'country' in types:
            address['country'] = short_value

    # Build full street address
    if address['street_number'] and address['route']:
        address['address1'] = f"{address['street_number']} {address['route']}"
    elif address['route']:
        address['address1'] = address['route']
    else:
        address['address1'] = ''

    return address

def get_processed_rows():
    """Get set of already processed row numbers"""
    if not os.path.exists(TRACKING_FILE):
        return set()

    processed = set()
    with open(TRACKING_FILE, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            processed.add(int(row['source_row_number']))
    return processed

def get_next_batch_number():
    """Find the next available batch number"""
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)
    batch = 1
    while os.path.exists(os.path.join(OUTPUT_FOLDER, f"companyUpload_{batch}.csv")):
        batch += 1
    return batch

def initialize_tracking_file():
    """Create tracking file if it doesn't exist"""
    if not os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, 'w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['source_row_number', 'business_name', 'batch_number', 'timestamp'])

def add_to_tracking(rows_data, batch_number):
    """Add processed rows to tracking file"""
    with open(TRACKING_FILE, 'a', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        timestamp = datetime.now().isoformat()
        for row_num, business_name in rows_data:
            writer.writerow([row_num, business_name, batch_number, timestamp])

def transform_batch(num_rows):
    """Transform a batch of unprocessed rows"""

    # Initialize tracking if needed
    initialize_tracking_file()

    # Get already processed rows
    processed_rows = get_processed_rows()

    # Get next batch number
    batch_number = get_next_batch_number()
    output_file = os.path.join(OUTPUT_FOLDER, f"companyUpload_{batch_number}.csv")

    # Process the CSV
    with open(SOURCE_FILE, 'r', encoding='utf-8') as infile:
        reader = csv.DictReader(infile)

        # Pax8 CSV format
        fieldnames = [
            'name', 'address1', 'address2', 'city', 'state', 'postal_code',
            'country', 'fax', 'phone', 'url', 'number_of_employees',
            'contact_first_name', 'contact_last_name', 'contact_phoneNumber',
            'contact_fax', 'contact_email'
        ]

        # Collect rows to process
        rows_to_write = []
        tracking_data = []
        current_row = 0

        for row in reader:
            current_row += 1

            # Skip already processed rows
            if current_row in processed_rows:
                continue

            # Skip rows without business name
            if not row.get('Business Name', '').strip():
                continue

            # Stop if we have enough rows
            if len(rows_to_write) >= num_rows:
                break

            # Get business details
            business_name = row.get('Business Name', '').strip()
            city = row.get('City', '').strip()
            state = row.get('State', '').strip()

            # Show progress
            print(f"  [{len(rows_to_write) + 1}/{num_rows}] {business_name} ({city}, {state})")

            # STEP 1: Find business info via Google Places API FIRST (fast)
            print(f"      Looking up...", end=' ', flush=True)
            biz_info = find_business_info(business_name, city, state)

            if not biz_info:
                print("⏭ Skipping - business not found")
                time.sleep(0.3)
                continue

            # Check for complete name mismatch (no words overlap)
            name_mismatch = biz_info.get('name_mismatch', False)
            if name_mismatch:
                print(f"⏭ Skipping - found completely different business")
                time.sleep(0.3)
                continue

            domain = biz_info.get('website')
            real_phone = biz_info.get('phone')
            validated_address = biz_info.get('address', {})
            location_mismatch = biz_info.get('location_mismatch', False)
            found_name = biz_info.get('found_name', business_name)

            if location_mismatch:
                print(f"⏭ Skipping - Google found different location")
                time.sleep(0.3)
                continue

            if not (domain and validated_address and validated_address.get('address1')):
                if real_phone:
                    print(f"⏭ Skipping - no validated address/website (has phone: {real_phone})")
                else:
                    print("⏭ Skipping - no validated address/website found")
                time.sleep(0.3)
                continue

            # Use Google's name if different from input
            if found_name and found_name != business_name:
                print(f"→ Using: '{found_name}'")
                business_name = found_name

            print(f"✓ {domain}")

            # STEP 2: AI verification ONLY for businesses that passed Google validation (slow)
            print(f"      Verifying with AI...", end=' ', flush=True)
            is_chain, chain_reason = is_chain_or_franchise(business_name, city, state, domain)
            if is_chain:
                print(f"⏭ Chain/franchise: {chain_reason}")
                continue
            print("✓ Valid small business")
            print(f"      Address: {validated_address.get('formatted_address', 'N/A')}")

            # Always generate phone number
            phone_number = generate_phone()

            # Use validated address from Google Places (required)
            use_address1 = expand_street_abbreviations(validated_address['address1'])
            use_city = validated_address.get('city') or city
            use_state = validated_address.get('state') or state
            use_postal = validated_address.get('postal_code') or row.get('Zipcode', '').strip()
            use_country = validated_address.get('country') or 'US'

            # Add delay to avoid rate limiting
            time.sleep(0.5)
            pax8_row = {
                'name': business_name,
                'address1': use_address1,
                'address2': '',
                'city': use_city,
                'state': use_state,
                'postal_code': use_postal,
                'country': use_country,
                'fax': '',
                'phone': phone_number,
                'url': domain,
                'number_of_employees': '',
                'contact_first_name': row.get('First Name', '').strip(),
                'contact_last_name': row.get('Last Name', '').strip(),
                'contact_phoneNumber': '',
                'contact_fax': '',
                'contact_email': row.get('Gmail Account', '').strip()
            }

            rows_to_write.append(pax8_row)
            tracking_data.append((current_row, pax8_row['name']))

        # Check if we got enough rows
        if len(rows_to_write) < num_rows:
            print(f"\n⚠️  Warning: Only {len(rows_to_write)} unprocessed rows available (requested {num_rows})")
            if len(rows_to_write) == 0:
                print("No more unprocessed rows available!")
                return False

        # Write output file
        with open(output_file, 'w', encoding='utf-8', newline='') as outfile:
            writer = csv.DictWriter(outfile, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows_to_write)

        # Update tracking file
        add_to_tracking(tracking_data, batch_number)

        # Print summary
        print(f"\n✓ Batch {batch_number} complete!")
        print(f"  Output: {output_file}")
        print(f"  Rows: {len(rows_to_write)}")
        print(f"  Total processed so far: {len(processed_rows) + len(rows_to_write)}")

        return True

def main():
    """Main function"""
    print("=== Pax8 CSV Batch Transformer ===\n")

    # Check for Google Places API key
    if GOOGLE_PLACES_API_KEY:
        print(f"✓ Google Places API enabled")
    else:
        print("⚠️  No Google Places API key - using placeholder data")
        print("   Set GOOGLE_PLACES_API_KEY env var for real lookups\n")

    # Check if source file exists
    if not os.path.exists(SOURCE_FILE):
        print(f"Error: Source file '{SOURCE_FILE}' not found!")
        return

    # Show stats
    processed_count = len(get_processed_rows())
    next_batch = get_next_batch_number()

    print(f"Source file: {SOURCE_FILE}")
    print(f"Already processed: {processed_count} rows")
    print(f"Next batch: #{next_batch}")
    print()

    # Ask user how many rows
    while True:
        try:
            num_rows = input("How many rows do you want to process? ")
            num_rows = int(num_rows)
            if num_rows <= 0:
                print("Please enter a positive number.")
                continue
            break
        except ValueError:
            print("Please enter a valid number.")
        except KeyboardInterrupt:
            print("\n\nCancelled.")
            return

    # Process the batch
    print(f"\nProcessing {num_rows} rows...")
    transform_batch(num_rows)

if __name__ == "__main__":
    main()
