#!/usr/bin/env python3
"""Non-interactive script to generate 8 companies and provision them via Pax8"""
import sys
import os

os.chdir('/Users/connordscale/conductor/workspaces/pax_tenants/bangalore')

from transform_to_pax8 import transform_batch
from pax8_automation import Pax8Client, PRODUCTS

# Step 1: Generate batch of 8 companies
print("=" * 50)
print("  Step 1: Generating batch of 8 companies")
print("=" * 50)
result = transform_batch(8)
if not result:
    print("Failed to generate batch!")
    sys.exit(1)

# Find the latest batch file
batch_dir = "output/batches"
batch_files = sorted([f for f in os.listdir(batch_dir) if f.startswith('companyUpload_') and f.endswith('.csv')],
                     key=lambda x: int(x.replace('companyUpload_', '').replace('.csv', '')))
latest_batch = os.path.join(batch_dir, batch_files[-1])
print(f"\nUsing batch: {latest_batch}")

# Step 2: Provision via Pax8
print("\n" + "=" * 50)
print("  Step 2: Provisioning via Pax8")
print("=" * 50)

client = Pax8Client()
if not client.authenticate():
    print("Failed to authenticate!")
    sys.exit(1)

product_id = "7b7b28cf-ec28-4955-a845-643b7dfd00af"
mpn_id = os.environ.get('PAX8_MPN_ID', '6979286')

import csv
companies = []
with open(latest_batch, 'r', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    for row in reader:
        companies.append(row)

print(f"\nProvisioning {len(companies)} companies...")

import json
import time
from datetime import datetime

results = []
for i, company in enumerate(companies, 1):
    print(f"\n[{i}/{len(companies)}] {company['name']}")

    print("  Creating company...", end=' ', flush=True)
    company_id, existed = client.create_company(company)
    if not company_id:
        print("FAILED")
        results.append({'company': company['name'], 'status': 'Failed', 'error': 'Company creation failed'})
        continue
    print(f"{'Found existing' if existed else 'Created'}: {company_id[:8]}...")

    print("  Creating contact...", end=' ', flush=True)
    contact_data = {
        'first_name': company['contact_first_name'],
        'last_name': company['contact_last_name'],
        'email': company['contact_email'],
        'phone': company.get('phone', '')
    }
    contact_id, contact_existed = client.create_contact(company_id, contact_data, ["Admin", "Billing", "Technical"])
    if not contact_id:
        print("FAILED")
        results.append({'company': company['name'], 'status': 'Failed', 'error': 'Contact creation failed'})
        continue
    print(f"{'Found existing' if contact_existed else 'Created'}: {contact_id[:8]}...")

    print("  Checking subscriptions...", end=' ', flush=True)
    has_sub, existing_sub_id = client.has_active_subscription(company_id, product_id)
    if has_sub:
        print(f"Already has subscription: {existing_sub_id[:8]}...")
        results.append({'company': company['name'], 'status': 'Skipped', 'existing_subscription_id': existing_sub_id})
        continue
    print("None found")

    print("  Placing order...", end=' ', flush=True)
    order_result = client.create_order(company_id, product_id, company, mpn_id, quantity=1, is_mock=False)
    if not order_result or not order_result.get('order_id'):
        print("FAILED")
        results.append({'company': company['name'], 'status': 'Failed', 'error': 'Order failed'})
        continue

    print(f"SUCCESS - Order: {order_result['order_id'][:8]}...")
    print(f"  Tenant: {order_result['tenant_domain']}")

    results.append({
        'status': 'Success',
        'company_name': company['name'],
        'company_id': company_id,
        'contact_id': contact_id,
        'tenant_domain': order_result['tenant_domain'],
        'order_id': order_result['order_id'],
        'start_date': order_result['start_date'],
        'end_date': order_result['estimated_end_date'],
        'cancellation_window_end': order_result['cancellation_window_end'],
    })
    time.sleep(1)

# Summary
print("\n" + "=" * 50)
print("  Summary")
print("=" * 50)

success = [r for r in results if r.get('status') == 'Success']
failed = [r for r in results if r.get('status') == 'Failed']
skipped = [r for r in results if r.get('status') == 'Skipped']

print(f"  Success: {len(success)}")
print(f"  Failed: {len(failed)}")
print(f"  Skipped: {len(skipped)}")

if success:
    print("\n  New Tenants:")
    for r in success:
        print(f"    - {r['company_name']}: {r['tenant_domain']}")

subs_dir = "output/subscriptions"
os.makedirs(subs_dir, exist_ok=True)
timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
output_file = os.path.join(subs_dir, f"subscriptions_{timestamp}.json")
with open(output_file, 'w') as f:
    json.dump(results, f, indent=2)
print(f"\n  Results saved to: {output_file}")
