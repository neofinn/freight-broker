"""Where leads come from: free US and Canadian government records, ImportYeti, and exports from any other platform."""

import csv
import json
import os
import re
import struct
import time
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
FMCSA_CENSUS = "https://data.transportation.gov/resource/az4n-8mr2.json"
EPA_PLANTS = "https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/2024_US/csv"
USASPENDING = "https://api.usaspending.gov/api/v2/"
IMPORTYETI = "https://data.importyeti.com/v1.0/powerquery/"

PROVINCES = {
    "Alberta": "AB", "British Columbia": "BC", "Manitoba": "MB", "New Brunswick": "NB", "Newfoundland and Labrador": "NL",
    "Newfoundland": "NL", "Northwest Territories": "NT", "Nova Scotia": "NS", "Nunavut": "NU", "Ontario": "ON",
    "Prince Edward Island": "PE", "Quebec": "QC", "Saskatchewan": "SK", "Yukon": "YT", "Yukon Territory": "YT",
}
# What a company may tell FMCSA its own trucks carry, by the word to search with.
CARGO = {
    "food": "crgo_coldfood", "produce": "crgo_produce", "meat": "crgo_meat", "beverages": "crgo_beverages",
    "paper": "crgo_paperprod", "metal": "crgo_metalsheet", "lumber": "crgo_logpole", "building": "crgo_bldgmat",
    "chemicals": "crgo_chem", "bulk": "crgo_drybulk", "grain": "crgo_grainfeed", "machinery": "crgo_machlrg",
    "farm": "crgo_farmsupp", "containers": "crgo_intermodal", "general": "crgo_genfreight",
}
NOT_A_SHIPPER = re.compile(
    r"\b(university|college|school|county|city of|state of|salvation army|church|electric (co|company|llc)|power|energy|"
    r"telephone|verizon|leasing|rental|truck (center|sales))\b", re.I)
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


def fetch(url: str, headers=None, body: dict | None = None) -> bytes:
    request = urllib.request.Request(url, headers=headers or {})
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        for wait in (5, 10, 20, None):  # free government services often ask callers to slow down
            try:
                with urllib.request.urlopen(request, timeout=180) as reply:
                    return reply.read()
            except urllib.error.HTTPError as error:
                if error.code != 429 or wait is None:
                    raise
                time.sleep(wait)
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


def from_fleets(cargo: str, region: str | None, limit: int) -> list[dict]:
    """US companies that run 10 or more of their own trucks to move their own goods, biggest fleet first."""
    if cargo not in CARGO:
        raise OfficeError(f"For us-fleets the product is one of: {', '.join(CARGO)}")
    where = ("status_code='A' AND carrier_operation='A' AND classdef='PRIVATE PROPERTY' AND phy_country='US' "
             f"AND {CARGO[cargo]}='X' AND crgo_utility IS NULL AND crgo_construct IS NULL AND crgo_passengers IS NULL "
             "AND power_units::number BETWEEN 10 AND 5000")
    if region:
        if not re.fullmatch("[A-Z]{2}", region):
            raise OfficeError("The region is a two-letter state")
        where += f" AND phy_state='{region}'"
    query = urllib.parse.urlencode({"$where": where, "$order": "power_units::number DESC", "$limit": limit * 2})
    found = []
    for row in json.loads(fetch(f"{FMCSA_CENSUS}?{query}")):
        name = row["legal_name"]
        if is_freight_company(name) or NOT_A_SHIPPER.search(name):
            continue
        email, officer = row.get("email_address"), row.get("company_officer_1", "").title()
        found.append({
            "name": name, "country": "US", "region": row.get("phy_state"), "city": row.get("phy_city"),
            "address": " ".join(row.get(part, "") for part in ("phy_street", "phy_city", "phy_state", "phy_zip")).strip(),
            "phone": row.get("phone"), "products": cargo, "volume": int(row["power_units"]),
            "volume_unit": "trucks of its own", "source": f"FMCSA company census, DOT {row['dot_number']}",
            # The address is often someone other than the officer, so never pair the two as one person.
            "contacts": [{"name": "", "title": f"Fleet contact on file. Officer: {officer}" if officer else "Fleet contact on file",
                          "email": email.lower(), "phone": row.get("phone", "")}] if email else []})
    return found[:limit]


def from_usda(product: str, region: str | None, limit: int, today: date) -> list[dict]:
    """Companies USDA's buying agency paid in the last year, mostly for food they must deliver around the country."""
    if len(product) < 3:
        raise OfficeError("Use a product word of three letters or more, such as beef")
    reply = json.loads(fetch(f"{USASPENDING}search/spending_by_category/recipient/", body={
        "filters": {"time_period": [{"start_date": str(today - timedelta(days=365)), "end_date": str(today)}],
                    "award_type_codes": ["A", "B", "C", "D"], "keywords": [product],
                    "agencies": [{"type": "awarding", "tier": "subtier", "name": "Agricultural Marketing Service"}]},
        "limit": 100, "page": 1}))
    found = []
    for row in reply["results"]:
        if len(found) == limit:
            break
        if row["amount"] <= 0 or not row["recipient_id"] or is_freight_company(row["name"]):
            continue
        place = json.loads(fetch(f"{USASPENDING}recipient/{row['recipient_id']}/"))["location"]
        if place.get("country_code") != "USA" or region not in (None, place.get("state_code")):
            continue
        found.append({
            "name": row["name"], "country": "US", "region": place["state_code"], "city": place.get("city_name"),
            "address": ", ".join(place[part] for part in ("address_line1", "city_name", "state_code", "zip")
                                 if place.get(part)),
            "products": f"{product} sold to USDA", "volume": int(row["amount"]),
            "volume_unit": "dollars of USDA orders in a year", "source": "USAspending.gov, USDA AMS contracts"})
    return found


def from_plants(folder: Path, industry: str, region: str | None, limit: int) -> list[dict]:
    """US factories in an industry, companies with the most sites first. The file has no shipment sizes."""
    path = folder / "epa-tri-2024.csv"
    if not path.exists():
        (folder / "epa-tri.part").write_bytes(fetch(EPA_PLANTS))
        (folder / "epa-tri.part").rename(path)
    sites, industries = {}, set()
    with path.open(newline="", encoding="utf-8", errors="replace") as file:
        for row in csv.DictReader(file):
            industries.add(row["23. INDUSTRY SECTOR"])
            if industry.lower() in row["23. INDUSTRY SECTOR"].lower() and region in (None, row["8. ST"]):
                sites[row["2. TRIFD"]] = row
    if not sites:
        raise OfficeError(f"No plants match. Industries: {', '.join(sorted(industries))}")
    companies = defaultdict(list)
    for row in sites.values():
        parent = row["17. STANDARD PARENT CO NAME"] or row["15. PARENT CO NAME"]
        companies[row["4. FACILITY NAME"] if parent in ("", "NA") else parent].append(row)
    ranked = sorted(companies.items(), key=lambda item: (-len(item[1]), item[0]))
    return [{
        "name": name, "country": "US", "region": rows[0]["8. ST"], "city": rows[0]["6. CITY"],
        "address": ", ".join(rows[0][part] for part in ("5. STREET ADDRESS", "6. CITY", "8. ST", "9. ZIP")),
        "products": rows[0]["23. INDUSTRY SECTOR"], "volume": len(rows), "volume_unit": "plants",
        "source": "EPA Toxics Release Inventory 2024"} for name, rows in ranked if not is_freight_company(name)][:limit]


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
