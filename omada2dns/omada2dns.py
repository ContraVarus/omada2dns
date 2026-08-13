import os
import time
import requests
import urllib3
import json
import ipaddress
from datetime import datetime

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

OMADA_URL = os.environ.get('OMADA_URL')
CLIENT_ID = os.environ.get('OMADA_CLIENT_ID')
CLIENT_SECRET = os.environ.get('OMADA_CLIENT_SECRET')
OMADA_ID = os.environ.get('OMADA_ID')
LOCAL_DOMAIN = os.environ.get('LOCAL_DOMAIN', 'hass.xy.')
INTERVAL = int(os.environ.get('SYNC_INTERVAL', 300))

ZONE_FILE_PATH = '/etc/coredns/omada.zone'
REVERSE_192_PATH = '/etc/coredns/reverse-192.zone'
REVERSE_10_PATH = '/etc/coredns/reverse-10.zone'

try:
    VLAN_MAP = json.loads(os.environ.get('VLAN_MAP', '{"1": ""}'))
except json.JSONDecodeError:
    print(f"[{datetime.now()}] Fehler: VLAN_MAP ist kein gültiges JSON. Nutze Fallback.")
    VLAN_MAP = {"1": ""}

def get_access_token():
    url = f"{OMADA_URL}/openapi/authorize/token?grant_type=client_credentials"
    payload = {
        "omadacId": OMADA_ID,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET
    }
    response = requests.post(url, json=payload, verify=False)
    response.raise_for_status()
    return response.json()['result']['accessToken']

def write_atomic(filepath, data):
    tmp_path = f"{filepath}.tmp"
    with open(tmp_path, 'w') as f:
        f.write(data)
    os.replace(tmp_path, filepath) # Überschreibt die Datei atomar

def fetch_clients(token):
    headers = {
        "Authorization": f"AccessToken={token}",
        "Content-Type": "application/json"
    }
    all_clients = []

    sites_url = f"{OMADA_URL}/openapi/v1/{OMADA_ID}/sites?page=1&pageSize=100"
    sites_response = requests.get(sites_url, headers=headers, verify=False)
    sites_response.raise_for_status()
    sites_data = sites_response.json().get('result', {}).get('data', [])

    for site in sites_data:
        site_id = site.get('siteId') or site.get('id')
        if not site_id: continue

        clients_url = f"{OMADA_URL}/openapi/v1/{OMADA_ID}/sites/{site_id}/clients?page=1&pageSize=1000"
        clients_response = requests.get(clients_url, headers=headers, verify=False)
        if clients_response.ok:
            all_clients.extend(clients_response.json().get('result', {}).get('data', []))

    return all_clients

def generate_zone_files(clients):
    serial = int(time.time())

    forward_data = f"""$ORIGIN {LOCAL_DOMAIN}
$TTL 300
@   IN  SOA ns1.{LOCAL_DOMAIN} admin.{LOCAL_DOMAIN} ( {serial} 7200 3600 1209600 3600 )
@   IN  NS  ns1.{LOCAL_DOMAIN}
ns1 IN  A   192.168.0.177

"""
    reverse_192_data = f"""$ORIGIN 168.192.in-addr.arpa.
$TTL 300
@   IN  SOA ns1.{LOCAL_DOMAIN} admin.{LOCAL_DOMAIN} ( {serial} 7200 3600 1209600 3600 )
@   IN  NS  ns1.{LOCAL_DOMAIN}

"""
    reverse_10_data = f"""$ORIGIN 10.in-addr.arpa.
$TTL 300
@   IN  SOA ns1.{LOCAL_DOMAIN} admin.{LOCAL_DOMAIN} ( {serial} 7200 3600 1209600 3600 )
@   IN  NS  ns1.{LOCAL_DOMAIN}

"""

    added_names = set()
    added_ips = set()
    base_domain_no_dot = LOCAL_DOMAIN.rstrip('.')

    for client in clients:
        ip = client.get('ip')
        name = client.get('name') or client.get('hostName')
        vid = str(client.get('vid', '1'))

        if ip and name:
            clean_name = "".join(c for c in name.lower() if c.isalnum() or c in ['-', '.'])

            if clean_name.endswith(f".{base_domain_no_dot}"):
                clean_name = clean_name[:-(len(base_domain_no_dot)+1)]
            elif clean_name == base_domain_no_dot:
                clean_name = "@"

            clean_name = clean_name.strip('.')
            if not clean_name: continue

            subdomain = VLAN_MAP.get(vid)

            if subdomain:
                fqdn = f"{clean_name}.{subdomain}.{LOCAL_DOMAIN}"
            else:
                fqdn = f"{clean_name}.{LOCAL_DOMAIN}"

            # Forward Record
            if fqdn not in added_names:
                forward_data += f"{fqdn}\tIN\tA\t{ip}\n"
                added_names.add(fqdn)

            # Reverse PTR Record
            if ip not in added_ips:
                try:
                    ip_obj = ipaddress.IPv4Address(ip)
                    rev_ptr = ip_obj.reverse_pointer
                    ptr_record = f"{rev_ptr}.\tIN\tPTR\t{fqdn}\n"

                    # IP-Präfix prüfen und in die passende Variable schreiben
                    if ip.startswith('192.168.'):
                        reverse_192_data += ptr_record
                    elif ip.startswith('10.'):
                        reverse_10_data += ptr_record

                    added_ips.add(ip)
                except ipaddress.AddressValueError:
                    pass

    return forward_data, reverse_192_data, reverse_10_data

def main():
    while True:
        try:
            print(f"[{datetime.now()}] Starte Omada Sync...")
            token = get_access_token()
            clients = fetch_clients(token)

            if clients:
                f_data, r192_data, r10_data = generate_zone_files(clients)

                write_atomic(ZONE_FILE_PATH, f_data)
                write_atomic(REVERSE_192_PATH, r192_data)
                write_atomic(REVERSE_10_PATH, r10_data)

                print(f"[{datetime.now()}] Zonen geschrieben (1x Forward, 2x Reverse). {len(clients)} Clients verarbeitet.")
            else:
                print(f"[{datetime.now()}] Warnung: Keine Clients gefunden.")

        except Exception as e:
            print(f"[{datetime.now()}] Fehler beim Sync: {e}")

        time.sleep(INTERVAL)

if __name__ == '__main__':
    main()
