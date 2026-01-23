#!/usr/bin/env python3
"""
Find business domains/websites using automated search
"""

import csv
import json
import time

def read_first_n_businesses(n=10):
    """Read first N businesses from the source CSV"""
    businesses = []
    with open("Gmail Set Up - Business Info-v3.csv", 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for i, row in enumerate(reader):
            if i >= n:
                break
            if row.get('Business Name', '').strip():
                businesses.append({
                    'name': row['Business Name'].strip(),
                    'address': row.get('Address', '').strip(),
                    'city': row.get('City', '').strip(),
                    'state': row.get('State', '').strip(),
                    'zipcode': row.get('Zipcode', '').strip()
                })
    return businesses

def format_search_query(business):
    """Format a search query for the business"""
    return f"{business['name']} {business['city']} {business['state']}"

def main():
    print("=== Business Domain Finder ===\n")

    # Read first 10 businesses
    businesses = read_first_n_businesses(10)

    print(f"Found {len(businesses)} businesses to look up:\n")

    results = []
    for i, biz in enumerate(businesses, 1):
        query = format_search_query(biz)
        print(f"{i}. {biz['name']} ({biz['city']}, {biz['state']})")
        print(f"   Search: {query}")

        # For now, just prepare the data
        # We'll need to actually perform searches manually or via API
        results.append({
            'business': biz,
            'search_query': query,
            'domain': None  # To be filled in
        })
        print()

    # Save results for manual lookup
    with open('domain_lookup_list.json', 'w') as f:
        json.dump(results, f, indent=2)

    print("✓ Search queries saved to domain_lookup_list.json")
    print("\nNext steps:")
    print("- I can use WebSearch to find domains for each business")
    print("- Or you can manually look them up and I'll update the CSV")

if __name__ == "__main__":
    main()
