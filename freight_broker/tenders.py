"""Open government freight contracts from SAM.gov and CanadaBuys. Both publish every notice as a free file."""

import csv
import io
import re
import urllib.request
from datetime import datetime, timezone

from .money import OfficeError

US_FILE = ("https://sam.gov/api/prod/fileextractservices/v1/api/download/Contract%20Opportunities/datagov/"
           "ContractOpportunitiesFullCSV.csv?privacy=Public")
CANADA_FILE = "https://canadabuys.canada.ca/opendata/pub/openTenderNotice-ouvertAvisAppelOffres.csv"
COLUMNS = ("closes", "country", "title", "number", "buyer", "kind", "place", "set_aside", "contact", "email", "phone", "link")
FREIGHT = re.compile(r"\b(freight|truckload|drayage|flatbed|trucking|hauling|haulage|line ?haul|"
                     r"transportation of|transport of)\b", re.I)
# Household moves, passengers, ships and spare parts share the freight codes, but a truck broker cannot serve them.
OTHER = re.compile(r"\b(moving services?|furniture|cubicle|courier|charter|tanker|passenger|bus|vehicle rental|bearing|"
                   r"command move|packing and crating|air transportation|trailers|towing|relocation|aircraft|elevator|purchase of)\b", re.I)
TRUCK_CODES = ("4841", "4842", "488510")  # NAICS: truck freight and arranging freight
PRODUCT_CODES = ("V112", "V115")  # US product codes: motor freight, vessel freight


def _rows(url: str, encoding: str):
    csv.field_size_limit(10**8)
    try:
        with urllib.request.urlopen(url, timeout=180) as reply:
            yield from csv.DictReader(io.TextIOWrapper(reply, encoding=encoding, errors="replace", newline=""))
    except OSError as error:
        raise OfficeError(f"Could not download the tender list: {error}") from None


def _when(text: str) -> datetime | None:
    try:
        when = datetime.fromisoformat((text or "").strip())
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def us_tender(row: dict) -> dict | None:
    code, title = row["NaicsCode"] or "", row["Title"]
    if row["Active"] != "Yes" or row["Type"] in ("Award Notice", "Justification", "Sale of Surplus Property"):
        return None
    if OTHER.search(title) or not (code.startswith(TRUCK_CODES) or row["ClassificationCode"] in PRODUCT_CODES
                                   or (FREIGHT.search(title) and row["ClassificationCode"][:1].isalpha())):
        return None
    return {"country": "US", "title": title.strip(), "buyer": row["Department/Ind.Agency"], "kind": row["Type"],
            "place": " ".join(filter(None, (row["PopCity"], row["PopState"], row["PopCountry"]))),
            "set_aside": "" if row["SetASide"].startswith("No Set") else row["SetASide"],
            "contact": row["PrimaryContactFullname"], "email": row["PrimaryContactEmail"],
            "phone": row["PrimaryContactPhone"], "link": row["Link"], "number": row["Sol#"] or row["NoticeId"],
            "deadline": _when(row["ResponseDeadLine"])}


def canada_tender(row: dict) -> dict | None:
    title = row["title-titre-eng"]
    freight_code = re.search(r"\*?7810180[0-3]|\*?78101[05]00|\*?781000", row["unspsc"])
    if OTHER.search(title) or not (freight_code or FREIGHT.search(title)) or "container" in title.lower():
        return None
    return {"country": "CA", "title": title.strip(), "buyer": row["contractingEntityName-nomEntitContractante-eng"],
            "kind": row["noticeType-avisType-eng"], "place": row["regionsOfDelivery-regionsLivraison-eng"],
            "set_aside": "", "contact": row["contactInfoName-informationsContactNom"],
            "email": row["contactInfoEmail-informationsContactCourriel"],
            "phone": row["contactInfoPhone-contactInfoTelephone"], "link": row["noticeURL-URLavis-eng"] or "https://canadabuys.canada.ca/en/tender-opportunities",
            "number": row["referenceNumber-numeroReference"],
            "deadline": _when(row["tenderClosingDate-appelOffresDateCloture"])}


def pick(rows, read, now: datetime) -> list[dict]:
    """The latest notice of each contract that is still open, soonest deadline first."""
    latest = {}
    for row in rows:
        tender = read(row)
        if tender and tender["deadline"] and tender["deadline"] > now:
            known = latest.get(tender["number"])
            if not known or tender["deadline"] >= known["deadline"]:
                latest[tender["number"]] = tender | {"closes": tender["deadline"].date().isoformat()}
    return sorted(latest.values(), key=lambda tender: tender["deadline"])


def open_tenders() -> list[dict]:
    now = datetime.now(timezone.utc)
    return sorted(pick(_rows(US_FILE, "cp1252"), us_tender, now) + pick(_rows(CANADA_FILE, "utf-8-sig"), canada_tender, now),
                  key=lambda tender: tender["deadline"])
