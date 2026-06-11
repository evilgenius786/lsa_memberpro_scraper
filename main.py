"""
LSA (Law Society of Alberta) Member Directory Scraper
=====================================================
Iterates over:  Status (Practicing, Non-Practicing) × Gender (Male, Female)
Scrapes:        Name, Email, Phone, Address
Saves:          Timestamped CSV

Usage:
    pip install requests beautifulsoup4 lxml
    python lsa_scraper.py
"""

import requests
import csv
import time
import re
import sys
from datetime import datetime
from bs4 import BeautifulSoup
from urllib.parse import urljoin, parse_qs, urlparse

# ---------- CONFIG ----------
OUTPUT_FILE = f"lsa_lawyers_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
DELAY = 1.5  # seconds between requests
BASE_URL = "https://lsa.memberpro.net/main/body.cfm"

SEARCH_PARAMS = {
    "menu": "directory",
    "submenu": "directoryPractisingMember",
    "action": "searchTop",
}

# Combinations to iterate
STATUSES = [
    ("PRAC", "Practicing"),
    ("NONP", "Non-Practicing"),
]

GENDERS = [
    ("M", "Male"),
    ("F", "Female"),
]

COOKIES = {
    "XN_CHECKLIST": "1",
    "LANGUAGE": "E",
}

HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "accept-language": "en-GB,en-US;q=0.9,en;q=0.8",
    "cache-control": "max-age=0",
    "content-type": "application/x-www-form-urlencoded",
    "origin": "https://lsa.memberpro.net",
    "referer": "https://lsa.memberpro.net/main/body.cfm?menu=directory&submenu=directoryPractisingMember&action=searchTop",
    "sec-ch-ua": '"Google Chrome";v="149", "Chromium";v="149", "Not)A;Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "same-origin",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
}

CSV_FIELDS = [
    "status", "gender", "name", "first_name", "last_name",
    "email", "phone", "address", "city", "firm",
    "record_id", "detail_url",
]


def get_session():
    session = requests.Session()
    session.headers.update(HEADERS)
    session.cookies.update(COOKIES)
    return session


# ──────────────────────────────────────────────
#  SEARCH: post the form for a status+gender combo
# ──────────────────────────────────────────────
def search(session, status_code, gender_code):
    """POST the directory search form and return the HTML."""
    data = {
        "person_nm": "",
        "first_nm": "",
        "member_status_cl": status_code,
        "city_nm": "",
        "location_nm": "",
        "gender_cl": gender_code,
        "language_cl": "",
        "area_ds": "",
        "mode": "search",
    }
    resp = session.post(BASE_URL, params=SEARCH_PARAMS, data=data, timeout=30)
    resp.raise_for_status()
    return resp.text


# ──────────────────────────────────────────────
#  PARSE SEARCH RESULTS → list of basic records
# ──────────────────────────────────────────────
def parse_listing(html):
    """
    Parse the search-results page.
    Returns (records, next_page_url | None).
    """
    soup = BeautifulSoup(html, "lxml")
    records = []

    # --- Try table-based results ---
    tables = soup.find_all("table")
    result_table = None
    for table in tables:
        th_texts = [th.get_text(strip=True).lower() for th in table.find_all("th")]
        header_blob = " ".join(th_texts)
        if any(kw in header_blob for kw in ["name", "last name", "surname", "member"]):
            result_table = table
            break
        # Fallback: check first row <td> text
        first_row = table.find("tr")
        if first_row:
            first_text = first_row.get_text(" ", strip=True).lower()
            if any(kw in first_text for kw in ["name", "last name", "city", "phone"]):
                result_table = table
                break

    if result_table:
        rows = result_table.find_all("tr")
        headers_list = []
        if rows:
            headers_list = [
                c.get_text(strip=True).lower().replace(" ", "_")
                for c in rows[0].find_all(["th", "td"])
            ]

        for row in rows[1:]:
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            rec = {}
            for i, cell in enumerate(cells):
                key = headers_list[i] if i < len(headers_list) else f"col_{i}"
                rec[key] = cell.get_text(separator=" ", strip=True)

            # Extract detail link
            link = row.find("a", href=True)
            if link:
                href = link["href"]
                rec["detail_url"] = urljoin(BASE_URL, href)
                qs = parse_qs(urlparse(href).query)
                rec["record_id"] = qs.get("record_id", [""])[0]
                rec["table_id"] = qs.get("table_id", [""])[0]
                link_text = link.get_text(strip=True)
                if link_text and "name" not in rec:
                    rec["name"] = link_text

            if any(v for v in rec.values() if v):
                records.append(rec)

    # --- Fallback: find links with record_id ---
    if not records:
        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            if "record_id" in href or "mode=detail" in href.lower():
                name = a_tag.get_text(strip=True)
                if name and len(name) > 2:
                    qs = parse_qs(urlparse(href).query)
                    records.append({
                        "name": name,
                        "detail_url": urljoin(BASE_URL, href),
                        "record_id": qs.get("record_id", [""])[0],
                        "table_id": qs.get("table_id", [""])[0],
                    })

    # --- Pagination ---
    next_url = None
    next_link = soup.find("a", string=re.compile(r"next|›|»|>>", re.I))
    if not next_link:
        next_link = soup.find("a", class_=re.compile(r"next", re.I))
    if next_link and next_link.get("href"):
        next_url = urljoin(BASE_URL, next_link["href"])

    return records, next_url


def collect_all_pages(session, first_html):
    """Follow pagination and return all records."""
    all_records = []
    html = first_html
    page = 1

    while True:
        records, next_url = parse_listing(html)
        all_records.extend(records)
        print(f"      page {page}: {len(records)} records", end="")

        if not next_url:
            print()
            break

        print(" → next")
        time.sleep(DELAY)
        resp = session.get(next_url, timeout=30)
        resp.raise_for_status()
        html = resp.text
        page += 1

        if page > 500:
            print("      [!] Safety cap reached at 500 pages.")
            break

    return all_records


# ──────────────────────────────────────────────
#  DETAIL PAGE → Name, Email, Phone, Address
# ──────────────────────────────────────────────
def fetch_detail(session, record):
    """Fetch the individual member detail page and extract contact info."""
    detail_url = record.get("detail_url", "")

    try:
        if record.get("record_id") and record.get("table_id"):
            # POST approach (matches the user's captured request)
            data = {
                "menu": "directory",
                "submenu": "directoryPractisingMember",
                "mode": "search",
                "record_id": record["record_id"],
                "table_id": record["table_id"],
            }
            resp = session.post(BASE_URL, data=data, timeout=30)
        elif detail_url:
            resp = session.get(detail_url, timeout=30)
        else:
            return {}
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"        [!] Detail fetch failed: {e}")
        return {}

    return parse_detail_page(resp.text)


def parse_detail_page(html):
    """Extract Name, Email, Phone, Address from a member detail page."""
    soup = BeautifulSoup(html, "lxml")
    info = {}
    full_text = soup.get_text(separator="\n", strip=True)

    # --- EMAIL ---
    mailto = soup.find("a", href=re.compile(r"mailto:", re.I))
    if mailto:
        info["email"] = mailto["href"].replace("mailto:", "").split("?")[0].strip()
    else:
        m = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", full_text)
        if m:
            info["email"] = m.group()

    # --- PHONE ---
    phone_patterns = [
        re.compile(r"(?:phone|tel|telephone|ph)[:\s]*([(\d\s).\-+]{7,20})", re.I),
        re.compile(r"(\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4})"),
    ]
    for pat in phone_patterns:
        m = pat.search(full_text)
        if m:
            info["phone"] = m.group(1).strip() if m.lastindex else m.group().strip()
            break

    # --- Label:Value tables (common in MemberPro) ---
    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            label = cells[0].get_text(strip=True).lower().rstrip(":")
            value = cells[1].get_text(separator=" ", strip=True)
            if not value:
                continue

            if "name" in label and "first" not in label and "last" not in label:
                info.setdefault("name", value)
            elif "first" in label:
                info["first_name"] = value
            elif "last" in label or "surname" in label:
                info["last_name"] = value
            elif label in ("email", "e-mail"):
                info.setdefault("email", value)
            elif any(k in label for k in ["phone", "tel"]) and "fax" not in label:
                info.setdefault("phone", value)
            elif any(k in label for k in ["address", "street", "location"]):
                info.setdefault("address", value)
            elif "city" in label:
                info["city"] = value
            elif any(k in label for k in ["firm", "organization", "company"]):
                info["firm"] = value

    # --- <dl> definition lists ---
    for dl in soup.find_all("dl"):
        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
            label = dt.get_text(strip=True).lower().rstrip(":")
            value = dd.get_text(separator=" ", strip=True)
            if "name" in label:
                info.setdefault("name", value)
            elif label in ("email", "e-mail"):
                info.setdefault("email", value)
            elif "phone" in label or "tel" in label:
                info.setdefault("phone", value)
            elif "address" in label or "location" in label:
                info.setdefault("address", value)
            elif "city" in label:
                info["city"] = value

    # --- <address> tag fallback ---
    if "address" not in info:
        addr_el = soup.find("address") or soup.find(
            attrs={"class": re.compile(r"address", re.I)}
        )
        if addr_el:
            info["address"] = addr_el.get_text(separator=", ", strip=True)

    # --- Build full name from parts ---
    if "name" not in info and ("first_name" in info or "last_name" in info):
        parts = [info.get("first_name", ""), info.get("last_name", "")]
        info["name"] = " ".join(p for p in parts if p)

    return info


# ──────────────────────────────────────────────
#  CSV OUTPUT
# ──────────────────────────────────────────────
def save_csv(records, filepath):
    if not records:
        print("[!] No records to save.")
        return

    all_keys = []
    seen = set()
    for k in CSV_FIELDS:
        all_keys.append(k)
        seen.add(k)
    for rec in records:
        for k in rec:
            if k not in seen:
                all_keys.append(k)
                seen.add(k)

    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=all_keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)

    print(f"  [saved] {len(records)} records → {filepath}")


# ──────────────────────────────────────────────
#  MAIN
# ──────────────────────────────────────────────
def main():
    session = get_session()

    combos = [(sc, sl, gc, gl) for sc, sl in STATUSES for gc, gl in GENDERS]
    total = len(combos)
    all_records = []
    seen_ids = set()  # deduplicate across combos

    for idx, (status_code, status_label, gender_code, gender_label) in enumerate(combos, 1):
        print(f"\n{'='*60}")
        print(f"  [{idx}/{total}] {status_label} + {gender_label}")
        print(f"{'='*60}")

        try:
            html = search(session, status_code, gender_code)
        except requests.RequestException as e:
            print(f"  [!] Search failed: {e}")
            time.sleep(DELAY)
            continue

        # Check for empty results
        lower = html.lower()
        if any(p in lower for p in [
            "no records found", "no results", "no members found",
            "0 record", "did not return any results",
        ]):
            print("  No results for this combination.")
            time.sleep(DELAY)
            continue

        # Collect listing records across all pages
        listing_records = collect_all_pages(session, html)
        print(f"  → {len(listing_records)} listing records total")

        if not listing_records:
            time.sleep(DELAY)
            continue

        # Fetch detail page for each record
        new_count = 0
        for i, rec in enumerate(listing_records, 1):
            rid = rec.get("record_id", "")
            dedup_key = rid or (rec.get("name", "") + rec.get("detail_url", ""))
            if dedup_key in seen_ids:
                continue
            seen_ids.add(dedup_key)

            print(f"    [{i}/{len(listing_records)}] {rec.get('name', rec.get('record_id', '?'))}")

            detail = fetch_detail(session, rec)
            time.sleep(DELAY)

            merged = {
                "status": status_label,
                "gender": gender_label,
                "record_id": rid,
                "detail_url": rec.get("detail_url", ""),
                "name": detail.get("name", rec.get("name", "")),
                "first_name": detail.get("first_name", ""),
                "last_name": detail.get("last_name", ""),
                "email": detail.get("email", ""),
                "phone": detail.get("phone", ""),
                "address": detail.get("address", ""),
                "city": detail.get("city", ""),
                "firm": detail.get("firm", ""),
            }

            all_records.append(merged)
            new_count += 1

            if len(all_records) % 50 == 0:
                print(f"\n  ** {len(all_records)} total records so far **\n")

        print(f"  → {new_count} new records added ({len(all_records)} total)")

        # Intermediate save after each combo (safety net)
        save_csv(all_records, OUTPUT_FILE)
        time.sleep(DELAY)

    save_csv(all_records, OUTPUT_FILE)
    print(f"\nDone. {len(all_records)} unique lawyers scraped.")


if __name__ == "__main__":
    main()