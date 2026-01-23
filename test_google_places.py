#!/usr/bin/env python3
"""
Test Google Places API for finding business websites
"""

import urllib.request
import urllib.parse
import json
import os

# You'll need a Google Places API key
# Get one at: https://console.cloud.google.com/apis/credentials
API_KEY = os.environ.get('GOOGLE_PLACES_API_KEY', '')

def find_business_website(business_name, city, state):
    """
    Find business website using Google Places API
    """
    if not API_KEY:
        print("ERROR: No API key set. Set GOOGLE_PLACES_API_KEY environment variable")
        print("Get a key at: https://console.cloud.google.com/apis/credentials")
        return None

    try:
        # Step 1: Find the place using Text Search
        query = f"{business_name} {city} {state}"
        encoded_query = urllib.parse.quote_plus(query)

        search_url = f"https://maps.googleapis.com/maps/api/place/textsearch/json?query={encoded_query}&key={API_KEY}"

        req = urllib.request.Request(search_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode('utf-8'))

        if data.get('status') != 'OK' or not data.get('results'):
            print(f"  No results found for: {query}")
            return None

        # Get the first result's place_id
        place_id = data['results'][0]['place_id']
        place_name = data['results'][0].get('name', 'Unknown')

        print(f"  Found: {place_name}")

        # Step 2: Get place details including website
        details_url = f"https://maps.googleapis.com/maps/api/place/details/json?place_id={place_id}&fields=website,formatted_phone_number&key={API_KEY}"

        req = urllib.request.Request(details_url)
        with urllib.request.urlopen(req, timeout=10) as response:
            details = json.loads(response.read().decode('utf-8'))

        if details.get('status') == 'OK':
            result = details.get('result', {})
            website = result.get('website')
            phone = result.get('formatted_phone_number')
            return {'website': website, 'phone': phone}

        return None

    except Exception as e:
        print(f"  Error: {e}")
        return None


# Test businesses
test_businesses = [
    ("Antojitos Izcalli", "Tuscaloosa", "AL"),
    ("Lane's Quickie Tacos", "Fairbanks", "AK"),
    ("Casa De Falafel", "Glendale", "AZ"),
    ("Meld Kitchen & Sandwich Bar", "Bentonville", "AR"),
    ("Del Campo Empanadas", "Fort Worth", "TX"),
]

print("=== Google Places API Test ===\n")

if not API_KEY:
    print("No API key found!")
    print("\nTo set up Google Places API:")
    print("1. Go to https://console.cloud.google.com/")
    print("2. Create a project (or select existing)")
    print("3. Enable 'Places API'")
    print("4. Create credentials (API Key)")
    print("5. Run: export GOOGLE_PLACES_API_KEY='your-key-here'")
    print("6. Re-run this script")
else:
    print(f"API Key: {API_KEY[:10]}...{API_KEY[-4:]}\n")

    for name, city, state in test_businesses:
        print(f"\nSearching: {name} ({city}, {state})")
        result = find_business_website(name, city, state)
        if result:
            print(f"  Website: {result.get('website', 'Not listed')}")
            print(f"  Phone: {result.get('phone', 'Not listed')}")
        else:
            print("  No details found")
