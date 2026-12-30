from collections import defaultdict
from datetime import datetime, timezone

from freight_broker import tenders

NOW = datetime(2027, 1, 2, tzinfo=timezone.utc)


def us(**changes):
    return defaultdict(str, {"Active": "Yes", "Type": "Solicitation", "Title": "Regional Drayage", "Sol#": "A1",
                             "NaicsCode": "484110", "ClassificationCode": "V112",
                             "ResponseDeadLine": "2027-01-08T10:00:00-05:00"} | changes)


def titles(rows, read=tenders.us_tender):
    return [(row["title"], row["closes"]) for row in tenders.pick(rows, read, NOW)]


def test_us_tenders():
    assert titles([us(), us(ResponseDeadLine="2027-01-20T10:00:00-05:00")]) == [("Regional Drayage", "2027-01-20")]
    for changes in ({"Active": "No"}, {"Type": "Award Notice"}, {"ResponseDeadLine": "2027-01-01T10:00:00-05:00"},
                    {"ResponseDeadLine": ""}, {"Title": "Furniture Moving"},
                    {"Title": "Haulage and Hoist Wire", "NaicsCode": "332618", "ClassificationCode": "4010"}):
        assert titles([us(**changes)]) == []


def test_canadian_tenders():
    row = defaultdict(str, {"title-titre-eng": "Flatbed Trucking Services", "unspsc": "*78100000",
                            "tenderClosingDate-appelOffresDateCloture": "2030-07-31T14:00:00"})
    assert titles([row], tenders.canada_tender) == [("Flatbed Trucking Services", "2030-07-31")]
    row["title-titre-eng"] = "National Moving Services"
    assert titles([row], tenders.canada_tender) == []
