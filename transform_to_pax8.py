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
from datetime import datetime

TRACKING_FILE = "processed_rows.csv"
SOURCE_FILE = "Gmail Set Up - Business Info-v3.csv"

def generate_phone():
    """Generate a placeholder US phone number in format XXX-XXX-XXXX"""
    area_code = random.randint(200, 999)
    exchange = random.randint(200, 999)
    number = random.randint(1000, 9999)
    return f"{area_code}-{exchange}-{number}"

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
    batch = 1
    while os.path.exists(f"companyUpload_{batch}.csv"):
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
    output_file = f"companyUpload_{batch_number}.csv"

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

            # Transform row
            pax8_row = {
                'name': row.get('Business Name', '').strip(),
                'address1': row.get('Address', '').strip(),
                'address2': '',
                'city': row.get('City', '').strip(),
                'state': row.get('State', '').strip(),
                'postal_code': row.get('Zipcode', '').strip(),
                'country': 'US',
                'fax': '',
                'phone': generate_phone(),
                'url': '',
                'number_of_employees': random.randint(1, 14),
                'contact_first_name': row.get('First Name', '').strip(),
                'contact_last_name': row.get('Last Name', '').strip(),
                'contact_phoneNumber': generate_phone(),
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
