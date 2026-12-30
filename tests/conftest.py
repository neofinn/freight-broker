from datetime import date, timedelta

import pytest

from freight_broker.office import Office
from freight_broker.store import FIRM_TEMPLATE, Store

TODAY = date(2027, 3, 1)


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


class Desk:
    """An office with shortcuts for moving a load along."""

    def __init__(self, path=":memory:", **firm):
        settings = FIRM_TEMPLATE | {
            "name": "Test Freight", "address": "1 T St", "reply_email": "us@test.example", "region": "NY", "us_broker_authority": "MC1", "us_bond_or_trust_active": True,
            "ontario_trust_account": True, "usd_cad": 1.4, "usd_cad_as_of": day(0)} | firm
        self.now = TODAY
        self.office = Office(Store(path), settings, today=lambda: self.now)
        self.customer = self.add_customer()

    def add_customer(self, **changes):
        return self.office.save_customer({
            "name": "Acme", "address": "1 A St", "email": "acme@example.com", "approved": True, "credit_limit": 10000,
            "currency": "USD", "terms_days": 30} | changes)

    def add_carrier(self, **changes):
        return self.office.save_carrier({
            "name": "Good Haul", "address": "2 B St", "email": "good@example.com", "country": "US", "usdot": "1",
            "mc": "1", "nsc": "1", "us_authority": True, "ca_authority": True, "authority_since": "2015-01-01",
            "safety_rating": "satisfactory", "auto_liability": 1000000, "cargo_insurance": 100000,
            "insurance_currency": "USD", "insurance_expires": day(200), "hazmat_authorized": False,
            "equipment": ["dry_van"], "agreement_signed_on": day(-100), "callback_verified_on": day(-2),
            "verified_on": day(-2), "do_not_use": False} | changes)

    def add_load(self, **changes):
        self.count = getattr(self, "count", 0) + 1
        return self.office.create_load(**({
            "customer_id": self.customer, "customer_ref": f"PO{self.count}", "origin_city": "Buffalo",
            "origin_region": "NY", "origin_country": "US", "shipper_name": "S", "shipper_address": "3 C St",
            "dest_city": "Chicago", "dest_region": "IL", "dest_country": "US", "consignee_name": "C",
            "consignee_address": "4 D St", "pickup_date": day(1), "delivery_date": day(2), "equipment": "dry_van",
            "commodity": "Paper", "weight_lb": 40000, "miles": 500, "declared_value": 50000, "value_currency": "USD",
            "hazmat": False} | changes))

    def approve(self, request):
        return self.office.decide(request["approval_id"], True)

    def booked(self, price=2000, **changes):
        load = self.add_load(**changes)
        self.approve(self.office.request_quote(load, price, 1000, "test"))
        self.office.customer_accepted(load, "yes")
        return load

    def covered(self, rate=1600, carrier=None, code="USD", **changes):
        load = self.booked(**changes)
        self.approve(self.office.request_tender(load, carrier or self.add_carrier(), rate, code))
        return load

    def delivered(self, **changes):
        load = self.covered(**changes)
        self.office.record_document(load, "signed_rate_con", "R")
        for status in ("dispatched", "in_transit", "delivered"):
            self.office.update_status(load, status, "driver called")
        self.office.record_document(load, "bol", "B")
        self.office.record_document(load, "pod", "P")
        return load


@pytest.fixture
def desk():
    return Desk()
