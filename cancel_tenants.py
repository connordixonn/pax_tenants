#!/usr/bin/env python3
"""Cancel Pax8 subscriptions by tenant domain - immediate cancellation (same day)"""

import sys
import os
import json
import glob
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pax8_automation import Pax8Client
from datetime import datetime

# Tenant domains to cancel (from admin@{domain}.onmicrosoft.com)
TENANTS_TO_CANCEL = [
    "thelongearcdsv69604",
    "fairfieldextre06750",
    "campmanitoumi03007",
    "ghostlightbook17080",
    "seedtotable91300",
    "fellowshiphobb99546",
    "wildflourbaker48861",
    "littleboxesthe78944",
    "thepartystarts57270",
    "robertwholeyco75055",
    "caveofthemound62159",
    "superstudio44973",
    "jpsonthewharf70552",
    "thelegacydance65520",
    "madeinomaha93926",
    "pinnacletax60921",
    "hansenhouseco48869",
    "alternativefue93787",
    "nextchapterboo12494",
    "thecoffeebar09056",
    "oakwoodtaxacco81152",
    "copperline05838",
    "connecticutacc90861",
    "riverportgrill26780",
    "clearpathtaxst81243",
    "lighthousecpas94176",
    "summitviewcpas11931",
    "cozycornerrest34568",
    "evergreentaxse44818",
    "mayanlandscapi61578",
    "pjlandscapinga00208",
    "elementslasers25364",
    "smithfieldstat55586",
    "automatedfinan83199",
    "merakiaccounti56272",
    "larklawngarden25728",
    "maplebar30601",
    "sageoatstradin22395",
    "volumeonethelo42179",
    "raptiscoffeein23147",
    "perkupespresso10286",
    "happymugcoffee36942",
    "strategicaccou02197",
    "moejoecoffeeco34590",
    "charliescoffee07175",
    "cubaneo82086",
    "creamsugar13691",
    "xclusivesgroom12464",
    "sweetcravingsb56325",
    "blossomsblessi39794",
    "crescentcitybr33463",
    "wildrockieslan00853",
    "greenclipslawn12830",
    "oceanbites35788",
    "valleylandscap38091",
    "twistedspoon66697",
    "scratchkitchen86707",
    "drycreekkitche95862",
    "multistatetaxr77284",
    "steelecapitalm91024",
    "waterviewgrill44649",
    "elitelawnlands51591",
    "thespicerack43910",
    "joynerkirkhamk89902",
    "roddydmcdowell07210",
    "taxdefensenetw37071",
    "michaelljohnso99517",
    "lengemannassoc02736",
    "smokersmithass03391",
    "tonystaxprepar60480",
    "dianamreedasso24413",
    "smithadvisoryg28538",
    "andersonbradsh99511",
    "GrandGrandTek1152022",
    "SarphagenquoVe2167023",
    "SmartLytortor5686607",
    "SmartEliteVer1786203",
    "DramarsoraSyst1109948",
    "PrimeTravelLT9433692",
    "TrivertriPacka6602339",
    "Nelzenmiralyxar5528192",
    "Solsynvophaver6608599",
    "ClearRatanahar9946436",
    "DynamicRavexvo8485334",
    "SynververData6994514",
    "Miralozennatek1561757",
    "LomarxarlumiTo8939100",
]


def load_tenant_mappings():
    """Load tenant_domain -> company_id mappings from all subscription JSON files"""
    mappings = {}

    json_files = glob.glob('output/subscriptions/subscriptions_*.json')
    for f in json_files:
        try:
            with open(f) as fp:
                data = json.load(fp)
                for item in data:
                    if item.get('status') == 'Success' and item.get('tenant_domain'):
                        # Extract domain without .onmicrosoft.com
                        domain = item['tenant_domain'].replace('.onmicrosoft.com', '')
                        mappings[domain] = {
                            'company_id': item.get('company_id'),
                            'company_name': item.get('company_name'),
                            'tenant_domain': item.get('tenant_domain')
                        }
        except:
            pass

    return mappings


def main():
    print("=" * 60)
    print("  Pax8 Subscription Cancellation (Same-Day)")
    print("=" * 60)
    print(f"  Tenants to cancel: {len(TENANTS_TO_CANCEL)}")
    print(f"  Cancel date: {datetime.now().strftime('%Y-%m-%d')} (today)")
    print("=" * 60)

    # Load mappings from our subscription records
    print("\nLoading tenant mappings from subscription records...")
    mappings = load_tenant_mappings()
    print(f"  Found {len(mappings)} tenant mappings")

    client = Pax8Client()
    if not client.authenticate():
        print("Failed to authenticate")
        return

    today = datetime.now().strftime('%Y-%m-%d')

    print("\n" + "=" * 60)
    print("  Cancelling Subscriptions")
    print("=" * 60)

    cancelled = 0
    not_found = []
    errors = []

    for tenant_domain in TENANTS_TO_CANCEL:
        print(f"\n[{tenant_domain}]")

        # Look up in our mappings
        mapping = mappings.get(tenant_domain)
        if not mapping:
            print(f"  ⏭ Not found in subscription records")
            not_found.append(tenant_domain)
            continue

        company_id = mapping['company_id']
        company_name = mapping['company_name']
        print(f"  Company: {company_name}")

        # Get active subscriptions for this company
        subs = client._request('GET', '/subscriptions', params={'companyId': company_id})
        if not subs or not subs.get('content'):
            print(f"  ⏭ No subscriptions found")
            not_found.append(tenant_domain)
            continue

        active_subs = [s for s in subs['content'] if s.get('status') in ['Active', 'Pending', 'PendingManual']]
        if not active_subs:
            print(f"  ⏭ No active subscriptions")
            not_found.append(tenant_domain)
            continue

        # Cancel each active subscription
        for sub in active_subs:
            sub_id = sub['id']
            print(f"  Subscription: {sub_id[:8]}... ({sub.get('status')})")

            # During 7-day NCE window: DELETE without cancelDate for immediate cancellation
            # DELETE returns 204 empty body on success
            try:
                import urllib.request
                url = f"https://api.pax8.com/v1/subscriptions/{sub_id}"
                req = urllib.request.Request(url, method='DELETE')
                req.add_header('Authorization', f'Bearer {client.access_token}')
                req.add_header('Content-Type', 'application/json')
                with urllib.request.urlopen(req, timeout=30) as response:
                    pass  # 204 = success
                cancel_success = True
            except urllib.error.HTTPError as e:
                print(f"  ✗ API Error {e.code}: {e.read().decode()}")
                cancel_success = False
            except Exception as e:
                print(f"  ✗ Error: {e}")
                cancel_success = False

            if cancel_success:
                # Verify cancellation
                updated_sub = client._request('GET', f'/subscriptions/{sub_id}')
                status = updated_sub.get('status', '')
                end_date = updated_sub.get('endDate', '').split('T')[0]
                if status in ['PendingCancel', 'Cancelled']:
                    print(f"  ✓ {status} - ends {end_date}")
                    cancelled += 1
                else:
                    print(f"  ? Status: {status}")
                    errors.append(tenant_domain)
            else:
                errors.append(tenant_domain)

    # Summary
    print("\n" + "=" * 60)
    print("  Summary")
    print("=" * 60)
    print(f"  Cancelled: {cancelled}")
    print(f"  Not found: {len(not_found)}")
    print(f"  Errors: {len(errors)}")

    if not_found:
        print(f"\n  Not found ({len(not_found)}):")
        for t in not_found:
            print(f"    - {t}")

    if errors:
        print(f"\n  Errors ({len(errors)}):")
        for t in errors:
            print(f"    - {t}")


if __name__ == "__main__":
    main()
