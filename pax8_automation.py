#!/usr/bin/env python3
"""
Pax8 M365 Tenant Automation Script
- Creates companies from companyUpload CSV
- Adds contacts to each company
- Orders M365 products (Exchange Online Plan 1 or M365 Business Basic no Teams)
"""

import csv
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

# Load .env file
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

# Pax8 API Configuration
PAX8_CLIENT_ID = os.environ.get('PAX8_CLIENT_ID', '')
PAX8_CLIENT_SECRET = os.environ.get('PAX8_CLIENT_SECRET', '')
PAX8_MPN_ID = os.environ.get('PAX8_MPN_ID', '')  # Microsoft Partner Network ID
PAX8_ADMIN_EMAIL = os.environ.get('PAX8_ADMIN_EMAIL', '')  # Email to receive all tenant credentials
PAX8_BASE_URL = "https://api.pax8.com/v1"
PAX8_AUTH_URL = "https://login.pax8.com/oauth/token"

# Output folders
BATCHES_FOLDER = "output/batches"
SUBSCRIPTIONS_FOLDER = "output/subscriptions"

# Product choices
PRODUCTS = {
    "1": {
        "name": "Exchange Online (Plan 1) [NCE]",
        "search": "Exchange Online Plan 1",
    },
    "2": {
        "name": "Microsoft 365 Business Basic (no Teams) [NCE]",
        # Lock to the exact Pax8 product to avoid search returning the wrong SKU
        "id": "7b7b28cf-ec28-4955-a845-643b7dfd00af",
        "search": "Business Basic no teams",
    }
}


class Pax8Client:
    def __init__(self):
        self.access_token = None
        self.token_expiry = None

    def _normalize_company_name(self, name):
        """Normalize company names for reliable matching across API responses."""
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
        """Get OAuth2 access token from Pax8"""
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
                print("✓ Authenticated with Pax8 API")
                return True
        except Exception as e:
            print(f"✗ Authentication failed: {e}")
            return False

    def _request_curl(self, method, url, data=None):
        """Fallback to curl for API requests when urllib fails"""
        # Hardcode DNS resolution for api.pax8.com (Fastly CDN)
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
                    print(f"✗ API Error {status_code}: {body}")
                    return None

                if body:
                    return json.loads(body)
            return None
        except Exception as e:
            print(f"✗ Curl Error: {e}")
            return None

    def _request(self, method, endpoint, data=None, params=None, retries=2):
        """Make authenticated request to Pax8 API with retry logic and curl fallback"""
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

        # Try urllib first
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            error_body = e.read().decode('utf-8')
            print(f"✗ API Error {e.code}: {error_body}")
            return None
        except urllib.error.URLError:
            # Fall back to curl
            return self._request_curl(method, url, data)

    def find_product(self, search_term):
        """Search for a product by name and return its ID"""
        result = self._request('GET', '/products', params={'search': search_term})
        if result and result.get('content'):
            # Exclude special pricing versions
            excluded = ['government', 'gcc', 'non-profit', 'nonprofit', 'education', 'student', 'faculty']

            # Filter for NCE products, excluding special pricing
            for product in result['content']:
                name = product.get('name', '').lower()
                is_nce = 'nce' in name or 'new commerce' in name
                is_excluded = any(ex in name for ex in excluded)

                if is_nce and not is_excluded:
                    return product

            # If no match, return first match (fallback)
            return result['content'][0]
        return None

    def find_company_by_name(self, name):
        """Search for existing company by name across all pages (exact normalized match)."""
        target = self._normalize_company_name(name)
        if not target:
            return None

        page = 0
        size = 100
        while True:
            result = self._request('GET', '/companies', params={'page': page, 'size': size})
            if not result:
                break
            for company in result.get('content', []) or []:
                company_name = company.get('name', '')
                if self._normalize_company_name(company_name) == target:
                    return company.get('id')

            page_info = result.get('page', {}) or {}
            total_pages = page_info.get('totalPages')
            if total_pages is None or page >= total_pages - 1:
                break
            page += 1

        return None

    def update_company_address(self, company_id, company_data):
        """Update a company's address and billing settings in Pax8"""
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
            "phone": company_data.get('phone', ''),
            "website": company_data.get('url', ''),
            "billOnBehalfOfEnabled": False
        }

        result = self._request('PUT', f'/companies/{company_id}', data=payload)
        return result is not None

    def create_company(self, company_data):
        """Create a new company in Pax8 or return existing one"""
        # First check if company already exists
        existing_id = self.find_company_by_name(company_data['name'])
        if existing_id:
            # Note: Existing companies may have different settings - can't update via API
            return existing_id, True  # Return ID and flag indicating it existed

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
            return result.get('id'), False  # Return ID and flag indicating it was created
        return None, False

    def get_contacts(self, company_id):
        """Get existing contacts for a company"""
        result = self._request('GET', f'/companies/{company_id}/contacts')
        if result and result.get('content'):
            return result['content']
        return []

    def create_contact(self, company_id, contact_data, contact_types):
        """Create a contact for a company with specified types"""
        # Check if contacts already exist
        existing = self.get_contacts(company_id)
        if existing:
            return existing[0].get('id'), True  # Return first contact ID and existed flag

        # Format types as objects with type and primary
        types_payload = [{"type": t, "primary": True} for t in contact_types]

        payload = {
            "firstName": contact_data['first_name'],
            "lastName": contact_data['last_name'],
            "email": contact_data['email'],
            "phone": contact_data.get('phone', '') or None,
            "types": types_payload
        }

        # Remove phone if empty (might cause validation issues)
        if not payload['phone']:
            del payload['phone']

        result = self._request('POST', f'/companies/{company_id}/contacts', data=payload)
        if result:
            return result.get('id'), False
        return None, False

    def get_commitment_id(self, product_id, term="Monthly"):
        """Get the commitment dependency ID for a product and term"""
        result = self._request('GET', f'/products/{product_id}/dependencies')
        if result and result.get('commitmentDependencies'):
            for dep in result['commitmentDependencies']:
                if dep.get('term') == term:
                    return dep.get('id')
        return None

    def get_company_subscriptions(self, company_id, product_id=None):
        """Get existing subscriptions for a company, optionally filtered by product"""
        result = self._request('GET', f'/subscriptions', params={'companyId': company_id})
        if result and result.get('content'):
            subs = result['content']
            if product_id:
                subs = [s for s in subs if s.get('productId') == product_id]
            return subs
        return []

    def has_active_subscription(self, company_id, product_id):
        """Check if company already has an active subscription for this product"""
        subs = self.get_company_subscriptions(company_id, product_id)
        for sub in subs:
            if sub.get('status') in ['Active', 'Pending']:
                return True, sub.get('id')
        return False, None

    def get_subscription(self, subscription_id):
        """Get subscription details by ID"""
        return self._request('GET', f'/subscriptions/{subscription_id}')

    def cancel_subscription(self, subscription_id, cancel_date=None):
        """Cancel a subscription at end of billing cycle.

        Args:
            subscription_id: The Pax8 subscription ID
            cancel_date: Optional YYYY-MM-DD date. If None, uses billingEnd from subscription.

        Returns:
            dict with cancellation details, or None on failure
        """
        # If no date provided, get the subscription to find billing end
        if not cancel_date:
            sub = self.get_subscription(subscription_id)
            if not sub:
                print(f"✗ Could not fetch subscription {subscription_id}")
                return None
            # Use billingEnd as the cancel date (end of current billing cycle)
            cancel_date = sub.get('billingEnd', '').split('T')[0]
            if not cancel_date:
                # Fallback to commitment end date
                cancel_date = sub.get('commitmentTermEnd', '').split('T')[0]

        if not cancel_date:
            print("✗ Could not determine cancel date")
            return None

        # Send DELETE request with cancelDate parameter
        result = self._request('DELETE', f'/subscriptions/{subscription_id}',
                               params={'cancelDate': cancel_date})

        if result is None:
            # DELETE might return empty body on success, check if subscription updated
            sub = self.get_subscription(subscription_id)
            if sub and sub.get('cancellationDate'):
                return {
                    'subscription_id': subscription_id,
                    'cancel_date': cancel_date,
                    'status': 'scheduled'
                }
            return None

        return {
            'subscription_id': subscription_id,
            'cancel_date': cancel_date,
            'status': 'scheduled',
            'response': result
        }

    def cancel_company_subscription(self, company_name, product_id=None):
        """Cancel subscription for a company by name.

        Args:
            company_name: Company name to search for
            product_id: Optional product ID to filter subscriptions

        Returns:
            dict with cancellation result, or None on failure
        """
        # Find the company
        company = self.find_company(company_name)
        if not company:
            print(f"✗ Company not found: {company_name}")
            return None

        company_id = company.get('id')
        print(f"  Found company: {company.get('name')} ({company_id})")

        # Get active subscriptions
        subs = self.get_company_subscriptions(company_id, product_id)
        active_subs = [s for s in subs if s.get('status') in ['Active', 'Pending']]

        if not active_subs:
            print(f"  No active subscriptions found")
            return None

        # Cancel each active subscription
        results = []
        for sub in active_subs:
            sub_id = sub.get('id')
            product_name = sub.get('productName', 'Unknown')
            print(f"  Cancelling: {product_name} ({sub_id})")

            result = self.cancel_subscription(sub_id)
            if result:
                print(f"  ✓ Scheduled for cancellation on {result.get('cancel_date')}")
                results.append(result)
            else:
                print(f"  ✗ Failed to cancel")

        return {
            'company_name': company.get('name'),
            'company_id': company_id,
            'cancellations': results
        }

    def create_order(self, company_id, product_id, company_data, mpn_id, quantity=1, is_mock=False, commitment_term="Monthly"):
        """Create an order for NCE product with all required provisioning details.
        Returns dict with order details for tracking, or None on failure."""

        # Get commitment dependency ID
        commitment_id = self.get_commitment_id(product_id, commitment_term)
        if not commitment_id:
            print(f"✗ Could not find commitment ID for term: {commitment_term}")
            return None

        # Generate tenant domain from company name + random suffix to ensure uniqueness
        import random
        base_name = ''.join(c for c in company_data['name'].lower() if c.isalnum())[:14]
        random_suffix = ''.join(random.choices('0123456789', k=5))
        tenant_domain = f"{base_name}{random_suffix}"

        # Calculate dates
        start_date = datetime.now()
        if commitment_term == "Monthly":
            # Monthly commitment renews every month
            end_date = start_date + timedelta(days=30)
        else:
            # Annual commitment
            end_date = start_date + timedelta(days=365)

        # Build provisioning details for Microsoft NCE
        # Send tenant credentials to admin email if configured, otherwise to contact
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
            "lineItems": [
                {
                    "productId": product_id,
                    "quantity": quantity,
                    "billingTerm": "Monthly",
                    "commitmentTermId": commitment_id,
                    "provisioningDetails": provisioning_details
                }
            ]
        }

        endpoint = '/orders'
        if is_mock:
            endpoint += '?isMock=true'

        result = self._request('POST', endpoint, data=payload)
        if result:
            # Return comprehensive order details for tracking
            # Note: API returns 'id' not 'orderId'
            # Extract subscription ID from lineItems
            subscription_id = None
            if result.get('lineItems'):
                subscription_id = result['lineItems'][0].get('subscriptionId')

            return {
                "order_id": result.get('id') or result.get('orderId'),
                "subscription_id": subscription_id,
                "tenant_domain": f"{tenant_domain}.onmicrosoft.com",
                "commitment_term": commitment_term,
                "commitment_id": commitment_id,
                "billing_term": "Monthly",
                "quantity": quantity,
                "start_date": start_date.strftime("%Y-%m-%d"),
                "estimated_end_date": end_date.strftime("%Y-%m-%d"),
                "cancellation_window_end": (start_date + timedelta(days=7)).strftime("%Y-%m-%d"),
                "api_response": result
            }
        return None


def load_companies_from_csv(csv_file):
    """Load company data from CSV file"""
    companies = []
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            companies.append(row)
    return companies


def main():
    print("=" * 50)
    print("  Pax8 M365 Tenant Automation")
    print("=" * 50)
    print()

    # Check credentials
    if not PAX8_CLIENT_ID or not PAX8_CLIENT_SECRET:
        print("✗ Missing Pax8 credentials!")
        print()
        print("Add to your .env file:")
        print("  PAX8_CLIENT_ID=your_client_id")
        print("  PAX8_CLIENT_SECRET=your_client_secret")
        print()
        print("Get credentials from: https://app.pax8.com → Settings → Developer")
        return

    # Initialize client
    client = Pax8Client()
    if not client.authenticate():
        return

    # Auto-select Business Basic (no Teams)
    choice = "2"

    selected_product = PRODUCTS[choice]
    print(f"\n✓ Selected: {selected_product['name']}")

    # Find product ID (use explicit ID when provided)
    if selected_product.get('id'):
        product_id = selected_product['id']
        print(f"  Using fixed product ID: {product_id}")
    else:
        print(f"  Searching for product in Pax8 catalog...", end=' ', flush=True)
        product = client.find_product(selected_product['search'])
        if not product:
            print("✗ Product not found!")
            return
        print(f"✓ Found: {product.get('name')}")
        product_id = product['id']

    # Find CSV file in batches folder
    os.makedirs(BATCHES_FOLDER, exist_ok=True)
    csv_files = [f for f in os.listdir(BATCHES_FOLDER) if f.startswith('companyUpload_') and f.endswith('.csv')]
    if not csv_files:
        print(f"\n✗ No companyUpload_*.csv files found in {BATCHES_FOLDER}/")
        print("  Run transform_to_pax8.py first to generate company data.")
        return

    csv_files.sort()
    print(f"\nFound CSV files in {BATCHES_FOLDER}/:")
    for i, f in enumerate(csv_files, 1):
        print(f"  {i}. {f}")
    print()

    while True:
        try:
            csv_choice = input(f"Select file (1-{len(csv_files)}): ").strip()
            idx = int(csv_choice) - 1
            if 0 <= idx < len(csv_files):
                break
        except ValueError:
            pass
        print("Invalid choice.")

    csv_file = os.path.join(BATCHES_FOLDER, csv_files[idx])
    companies = load_companies_from_csv(csv_file)
    print(f"\n✓ Loaded {len(companies)} companies from {csv_file}")

    # Confirm before proceeding
    print()
    print("=" * 50)
    print(f"  Ready to create {len(companies)} M365 tenants")
    print(f"  Product: {selected_product['name']}")
    print("=" * 50)
    print()

    # Get MPN ID
    mpn_id = PAX8_MPN_ID
    if not mpn_id:
        print("\n⚠️  Microsoft Partner Network ID (MPN ID) is required for NCE orders.")
        print("   Find yours at: https://partner.microsoft.com/dashboard/v2/account-settings/organization/identity")
        mpn_id = input("\nEnter your MPN ID: ").strip()
        if not mpn_id:
            print("MPN ID is required. Exiting.")
            return
        # Optionally save to .env
        save_mpn = input("Save MPN ID to .env file? (y/n): ").strip().lower() == 'y'
        if save_mpn:
            with open('.env', 'a') as f:
                f.write(f"\nPAX8_MPN_ID={mpn_id}\n")
            print("✓ MPN ID saved to .env")
    else:
        print(f"\n✓ Using MPN ID from .env: {mpn_id}")

    # Ask for test mode
    test_mode = input("\nRun in TEST mode? (y/n): ").strip().lower() == 'y'
    if test_mode:
        print("\n⚠️  TEST MODE - No real orders will be placed")
    else:
        confirm = input("\n⚠️  This will create REAL orders. Type 'yes' to confirm: ").strip()
        if confirm.lower() != 'yes':
            print("Cancelled.")
            return

    # Process each company
    print("\n" + "=" * 50)
    print("  Processing Companies")
    print("=" * 50)

    results = []
    for i, company in enumerate(companies, 1):
        print(f"\n[{i}/{len(companies)}] {company['name']}")

        # Step 1: Create company (or find existing)
        print("  Creating company...", end=' ', flush=True)
        company_id, existed = client.create_company(company)
        if not company_id:
            print("✗ Failed to create company")
            results.append({'company': company['name'], 'status': 'Failed', 'error': 'Company creation failed'})
            continue
        if existed:
            print(f"✓ Found existing: {company_id[:8]}...")
        else:
            print(f"✓ Created: {company_id[:8]}...")

        # Step 2: Create contact (as Admin, Billing, Technical)
        print("  Creating contact...", end=' ', flush=True)
        contact_data = {
            'first_name': company['contact_first_name'],
            'last_name': company['contact_last_name'],
            'email': company['contact_email'],
            'phone': company.get('phone', '')
        }
        contact_id, contact_existed = client.create_contact(company_id, contact_data, ["Admin", "Billing", "Technical"])
        if not contact_id:
            print("✗ Failed to create contact")
            results.append({'company': company['name'], 'status': 'Failed', 'error': 'Contact creation failed'})
            continue
        if contact_existed:
            print(f"✓ Found existing: {contact_id[:8]}...")
        else:
            print(f"✓ Created: {contact_id[:8]}...")

        # Step 3: Check for existing subscription first
        print("  Checking existing subscriptions...", end=' ', flush=True)
        has_sub, existing_sub_id = client.has_active_subscription(company_id, product_id)
        if has_sub:
            print(f"⏭ Already has subscription: {existing_sub_id[:8]}...")
            results.append({
                'company': company['name'],
                'status': 'Skipped',
                'error': 'Already has active subscription',
                'company_id': company_id,
                'existing_subscription_id': existing_sub_id
            })
            continue

        # Step 4: Create order
        print("✓ No existing subscription")
        print("  Placing order...", end=' ', flush=True)
        order_result = client.create_order(company_id, product_id, company, mpn_id, quantity=1, is_mock=test_mode)
        if not order_result or not order_result.get('order_id'):
            print("✗ Failed to place order")
            results.append({'company': company['name'], 'status': 'Failed', 'error': 'Order failed', 'company_id': company_id})
            continue
        order_id_display = order_result['order_id'][:8] if order_result['order_id'] else 'N/A'
        print(f"✓ Order ID: {order_id_display}...")

        # Build comprehensive subscription record
        subscription_record = {
            # Status
            'status': 'Success' if not test_mode else 'Test Success',
            'created_at': datetime.now().isoformat(),

            # Company Info
            'company_name': company['name'],
            'company_id': company_id,
            'company_address': f"{company['address1']}, {company['city']}, {company['state']} {company['postal_code']}",
            'company_website': company.get('url', ''),
            'company_phone': company.get('phone', ''),

            # Contact Info
            'contact_id': contact_id,
            'contact_first_name': company['contact_first_name'],
            'contact_last_name': company['contact_last_name'],
            'contact_email': company['contact_email'],

            # Product Info
            'product_id': product_id,
            'product_name': selected_product['name'],

            # Order Info
            'order_id': order_result['order_id'],

            # Tenant Info
            'tenant_domain': order_result['tenant_domain'],

            # Subscription Dates
            'subscription_start_date': order_result['start_date'],
            'subscription_end_date': order_result['estimated_end_date'],
            'cancellation_window_end': order_result['cancellation_window_end'],

            # Commitment Details
            'commitment_term': order_result['commitment_term'],
            'commitment_id': order_result['commitment_id'],
            'billing_term': order_result['billing_term'],
            'quantity': order_result['quantity'],

            # API Response (for debugging)
            'api_response': order_result['api_response']
        }

        results.append(subscription_record)

        # Small delay between companies
        time.sleep(1)

    # Summary
    print("\n" + "=" * 50)
    print("  Summary")
    print("=" * 50)

    success_count = sum(1 for r in results if r.get('status', '').endswith('Success'))
    skipped_count = sum(1 for r in results if r.get('status') == 'Skipped')
    fail_count = len(results) - success_count - skipped_count

    print(f"\n  Total: {len(results)}")
    print(f"  Success: {success_count}")
    print(f"  Skipped (already had subscription): {skipped_count}")
    print(f"  Failed: {fail_count}")

    # Save comprehensive results to JSON
    os.makedirs(SUBSCRIPTIONS_FOLDER, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    results_json = os.path.join(SUBSCRIPTIONS_FOLDER, f"subscriptions_{timestamp}.json")
    with open(results_json, 'w') as f:
        json.dump(results, f, indent=2)
    print(f"\n  Full details saved to: {results_json}")

    # Save subscription management CSV (easier to work with)
    successful_results = [r for r in results if r.get('status', '').endswith('Success')]
    if successful_results:
        results_csv = os.path.join(SUBSCRIPTIONS_FOLDER, f"subscriptions_{timestamp}.csv")
        csv_fields = [
            'company_name', 'company_id', 'contact_email', 'contact_first_name', 'contact_last_name',
            'tenant_domain', 'order_id', 'product_name',
            'subscription_start_date', 'subscription_end_date', 'cancellation_window_end',
            'commitment_term', 'billing_term', 'quantity', 'status', 'created_at'
        ]
        with open(results_csv, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(successful_results)
        print(f"  Subscription CSV saved to: {results_csv}")

    # Show upcoming dates
    if successful_results:
        print("\n" + "=" * 50)
        print("  Subscription Management Info")
        print("=" * 50)
        print("\n  Upcoming Cancellation Windows (7-day window to cancel/decrease):")
        for r in successful_results[:5]:  # Show first 5
            print(f"    • {r['company_name']}: ends {r['cancellation_window_end']}")
        if len(successful_results) > 5:
            print(f"    ... and {len(successful_results) - 5} more (see CSV)")

        print("\n  Subscription Renewal Dates:")
        for r in successful_results[:5]:
            print(f"    • {r['company_name']}: renews {r['subscription_end_date']}")
        if len(successful_results) > 5:
            print(f"    ... and {len(successful_results) - 5} more (see CSV)")

    if not test_mode:
        print("\n⚠️  M365 tenant credentials will be emailed to each contact_email")
        print("   Check those inboxes for Microsoft provisioning emails!")

    print("\n✓ Done!")


if __name__ == "__main__":
    main()
