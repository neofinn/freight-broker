"""Where leads come from: official Canadian importer lists, ImportYeti's US data, and exports from any other platform."""

import csv
import json
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .money import OfficeError

# Canadian Importers Database, 2024 data, Open Government Licence - Canada.
CANADA_FILES = "https://ised-isde.canada.ca/site/ised/sites/default/files/documents/"
CANADA_IMPORTERS = "cid-bdic-majorimportersbyhs6bycountry2024.xls"
CANADA_PRODUCTS = "cid-bdic-hs6description2024.xls"
IMPORTYETI = "https://data.importyeti.com/v1.0/powerquery/"

PROVINCES = {
    "Alberta": "AB", "British Columbia": "BC", "Manitoba": "MB", "New Brunswick": "NB", "Newfoundland and Labrador": "NL",
    "Newfoundland": "NL", "Northwest Territories": "NT", "Nova Scotia": "NS", "Nunavut": "NU", "Ontario": "ON",
    "Prince Edward Island": "PE", "Quebec": "QC", "Saskatchewan": "SK", "Yukon": "YT", "Yukon Territory": "YT",
}
# Other freight companies show up as importers of record. They are competitors, not customers.
FREIGHT_COMPANY = re.compile(
    r"\b(logistics?|logistique|freight|forward(ers?|ing)|customs?|courier|cargo|shipping|transport(ation)?|"
    r"trucking|brokers?|fedex|ups|dhl|purolator|kuehne|schenker|expeditors)\b", re.I)
# Column names seen in ImportGenius, Panjiva, Datamyne, Volza and similar exports.
COLUMNS = {
    "name": ("consignee", "consignee name", "importer", "importer name", "us importer", "buyer", "company", "company name"),
    "address": ("consignee address", "importer address", "buyer address", "company address", "address"),
    "country": ("consignee country", "importer country", "country"),
    "region": ("consignee state", "importer state", "state", "province", "region"),
    "city": ("consignee city", "importer city", "city"),
    "website": ("website", "domain", "company website", "company domain"),
    "phone": ("phone", "consignee phone", "company phone"),
    "products": ("product description", "product", "goods description", "commodity", "description", "products"),
}


def is_freight_company(name: str) -> bool:
    return bool(FREIGHT_COMPANY.search(name))


def fetch(url: str, headers=None) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=180) as reply:
            return reply.read()
    except urllib.error.HTTPError as error:
        detail = error.read(300).decode(errors="replace")
        raise OfficeError(f"{urllib.parse.urlsplit(url).hostname} refused the request ({error.code}): {detail}") from None
    except OSError as error:
        raise OfficeError(f"Could not reach {urllib.parse.urlsplit(url).hostname}: {error}") from None


# ---- Canada -------------------------------------------------------------------------------


def _records(data: bytes):
    """Split a binary Excel sheet into (type, body) records."""
    at = 0
    while at < len(data):
        kind = data[at]
        at += 1
        if kind & 0x80:
            kind = kind & 0x7F | (data[at] & 0x7F) << 7
            at += 1
        size = shift = 0
        while True:
            byte = data[at]
            at += 1
            size |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        yield kind, data[at:at + size]
        at += size


def read_sheet(path: Path):
    """Rows of the first sheet, by column title. Reads only the inline text these government files use."""
    row, titles = {}, None
    data = zipfile.ZipFile(path).read("xl/worksheets/sheet1.bin")
    for kind, body in [*_records(data), (0, b"")]:
        if kind == 0:  # a new row starts, so the last one is complete
            if row and titles is None:
                titles = row
            elif row:
                yield {titles[column]: text for column, text in row.items()}
            row = {}
        elif kind == 62:  # a text cell
            column, length = struct.unpack_from("<I", body)[0], struct.unpack_from("<I", body, 9)[0]
            row[column] = body[13:13 + 2 * length].decode("utf-16-le")


def from_canada(folder: Path, product: str, region: str | None, limit: int) -> list[dict]:
    """Canadian companies that import a product from the United States, by how many product lines they bring in."""
    for name in (CANADA_IMPORTERS, CANADA_PRODUCTS):
        if not (folder / name).exists():
            data = fetch(CANADA_FILES + name)
            (folder / f"{name}.part").write_bytes(data)
            (folder / f"{name}.part").rename(folder / name)
    names = {row["HS6-SH6"]: row["DESCRIPTION_ENG"] for row in read_sheet(folder / CANADA_PRODUCTS)}
    words = product.lower().split()
    if product.isdigit():
        codes = {code for code in names if code.startswith(product)}
    else:
        codes = {code for code, text in names.items() if all(word in text.lower() for word in words)}
    if not codes:
        raise OfficeError(f"No customs product matches {product!r}. Try one plain word, or the start of an HS code")
    lines, places = defaultdict(set), {}
    for row in read_sheet(folder / CANADA_IMPORTERS):
        if row["COUNTRY"] == "United States" and row["HS6-SH6"] in codes:
            company = row["COMPANY-ENTREPRISE"]
            lines[company].add(row["HS6-SH6"])
            places[company] = (row.get("CITY-VILLE"), row.get("PROVINCE_ENG"), row.get("POSTAL_CODE-CODE_POSTAL"))
    result = []
    for company in sorted(lines, key=lambda name: (-len(lines[name]), name)):
        city, province, postal = places[company]
        code = PROVINCES.get(province)
        if is_freight_company(company) or (region and code != region):
            continue
        result.append({
            "name": company, "country": "CA" if code else "US", "region": code or province, "city": city,
            "address": ", ".join(part for part in (city, province, postal) if part),
            "products": "; ".join(names[code] for code in sorted(lines[company])[:5]),
            "volume": len(lines[company]), "volume_unit": "matching product lines from the US in 2024",
            "source": "Canadian Importers Database 2024"})
        if len(result) == limit:
            break
    return result


# ---- United States ------------------------------------------------------------------------


def _values(value) -> list[str]:
    """ImportYeti gives lists of text, or lists of {"key": text}."""
    items = value if isinstance(value, list) else [value]
    return [str(item.get("key") if isinstance(item, dict) else item) for item in items if item]


def importyeti_lead(row: dict, trade: str) -> dict | None:
    """One company from ImportYeti's ranked list, or None if it is no use to a North American broker."""
    name = row.get("company_name") or row.get("key")
    country = row.get("company_country_code")
    if not name or country not in ("US", "CA") or is_freight_company(name):
        return None
    address = next(iter(_values(row.get("company_address"))), "")
    state = re.search(r"\b([A-Za-z]{2}),? \d{5}\b", address)
    sites = [re.sub(r"^www\.", "", site.lower()) for site in _values(row.get("company_website"))]
    contact = row.get("company_contact_info") or {}
    emails = {email.lower() for email in _values(row.get("company_contact_info_emails") or contact.get("emails"))}
    if sites:  # shipping papers often carry the forwarder's address, so keep only the company's own
        emails = {email for email in emails if any(site.endswith(email.split("@")[-1]) for site in sites)}
    phones = _values(row.get("company_main_phone_number") or row.get("company_contact_info_phone_numbers")
                     or contact.get("phone_numbers"))
    return {
        "name": name, "country": country, "region": state.group(1).upper() if state else None, "city": None,
        "address": address, "website": sites[0] if sites else None, "phone": phones[0] if phones else None,
        "products": "; ".join(_values(row.get("product_descriptions"))[:5]),
        "volume": row.get("doc_count") or row.get("total_shipments") or 0,
        "volume_unit": f"ocean {trade} shipments", "source": f"ImportYeti US {trade}",
        "emails": sorted(emails)[:3]}


def from_importyeti(trade: str, product: str, region: str | None, limit: int, today: date) -> tuple[list[dict], str]:
    """US importers or exporters of a product over the last year. Costs 1 ImportYeti credit per 10 companies."""
    key = os.environ.get("IMPORTYETI_API_KEY")
    if not key:
        raise OfficeError("Set IMPORTYETI_API_KEY first. The key is in ImportYeti under My Account, Settings, API Credits")
    if limit > 100:
        raise OfficeError("Ask ImportYeti for 100 companies or fewer at a time, because each one costs credits")
    query = {"page_size": limit, "start_date": (today - timedelta(days=365)).strftime("%m/%d/%Y"),
             "hs_code" if product.isdigit() else "product_description": f"{product}*" if product.isdigit() else product}
    reply = json.loads(fetch(f"{IMPORTYETI}us-{trade}/companies?{urllib.parse.urlencode(query)}",
                             {"IYApiKey": key, "Accept": "application/json", "User-Agent": "freight-broker"}))
    found = [importyeti_lead(row, trade) for row in reply["data"]["data"]]
    found = [{**lead, "products": lead["products"] or product} for lead in found
             if lead and region in (None, lead["region"])]
    return found, f"ImportYeti charged {reply.get('requestCost')} credits, {reply.get('creditsRemaining')} left"


# ---- Any other platform -------------------------------------------------------------------


def read_csv(path: Path) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            return [{(title or "").strip().lower(): (value or "").strip() for title, value in row.items()
                     if isinstance(value, str)} for row in csv.DictReader(file)]
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise OfficeError(f"Cannot read {path} as a CSV file: {error}") from None


def from_csv(path: Path, source: str) -> list[dict]:
    """Leads from a platform's export. One row per shipment or per company both work."""
    rows = read_csv(path)
    titles = rows[0].keys() if rows else ()
    used = {field: next((title for title in names if title in titles), None) for field, names in COLUMNS.items()}
    if not used["name"]:
        raise OfficeError(f"No company column found. Name one column {' or '.join(COLUMNS['name'][:4])}")
    found = {}
    for row in rows:
        facts = {field: row.get(title, "") if title else "" for field, title in used.items()}
        if not facts["name"] or is_freight_company(facts["name"]):
            continue
        country = facts["country"].upper()
        facts["country"] = "CA" if country in ("CA", "CAN", "CANADA") else "US" if country in (
            "", "US", "USA", "UNITED STATES") else None
        if not facts["country"]:
            continue
        lead = found.setdefault((facts["name"].upper(), facts["country"]), facts | {
            "products": [], "volume": 0, "volume_unit": "rows in the export", "source": source})
        lead["volume"] += 1
        if facts["products"] and facts["products"] not in lead["products"] and len(lead["products"]) < 5:
            lead["products"].append(facts["products"][:200])
    return [lead | {"products": "; ".join(lead["products"])} for lead in found.values()]
