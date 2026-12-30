"""SQLite storage and the firm's settings file."""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .money import OfficeError

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, address TEXT NOT NULL, email TEXT NOT NULL,
  approved INTEGER NOT NULL, credit_limit_cents INTEGER NOT NULL, currency TEXT NOT NULL,
  terms_days INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS carriers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, address TEXT NOT NULL, email TEXT NOT NULL,
  country TEXT NOT NULL, usdot TEXT, mc TEXT, nsc TEXT,
  us_authority INTEGER NOT NULL, ca_authority INTEGER NOT NULL, authority_since TEXT,
  safety_rating TEXT NOT NULL, auto_liability_cents INTEGER NOT NULL, cargo_cents INTEGER NOT NULL,
  insurance_currency TEXT NOT NULL, insurance_expires TEXT, hazmat_authorized INTEGER NOT NULL,
  equipment TEXT NOT NULL, verified_on TEXT, callback_verified_on TEXT, agreement_signed_on TEXT,
  do_not_use INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS loads (
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id), customer_ref TEXT NOT NULL,
  origin_city TEXT NOT NULL, origin_region TEXT NOT NULL, origin_country TEXT NOT NULL,
  shipper_name TEXT NOT NULL, shipper_address TEXT NOT NULL,
  dest_city TEXT NOT NULL, dest_region TEXT NOT NULL, dest_country TEXT NOT NULL,
  consignee_name TEXT NOT NULL, consignee_address TEXT NOT NULL,
  pickup_date TEXT NOT NULL, delivery_date TEXT NOT NULL, equipment TEXT NOT NULL,
  commodity TEXT NOT NULL, weight_lb INTEGER NOT NULL, miles INTEGER NOT NULL,
  declared_value_cents INTEGER NOT NULL, value_currency TEXT NOT NULL, hazmat INTEGER NOT NULL,
  customs_broker TEXT, status TEXT NOT NULL,
  sell_cents INTEGER, sell_currency TEXT,
  carrier_id INTEGER REFERENCES carriers(id), buy_cents INTEGER, buy_currency TEXT, covered_on TEXT,
  delivered_on TEXT, invoiced_on TEXT, due_on TEXT, tax_cents INTEGER NOT NULL DEFAULT 0,
  carrier_payment_approved_on TEXT, UNIQUE (customer_id, customer_ref));
CREATE TABLE IF NOT EXISTS documents (
  load_id INTEGER NOT NULL REFERENCES loads(id), kind TEXT NOT NULL, reference TEXT NOT NULL,
  amount_cents INTEGER, recorded_on TEXT NOT NULL, PRIMARY KEY (load_id, kind));
CREATE TABLE IF NOT EXISTS charges (
  id INTEGER PRIMARY KEY, load_id INTEGER NOT NULL REFERENCES loads(id), side TEXT NOT NULL,
  description TEXT NOT NULL, amount_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY, load_id INTEGER NOT NULL REFERENCES loads(id), side TEXT NOT NULL,
  amount_cents INTEGER NOT NULL, paid_on TEXT NOT NULL, reference TEXT NOT NULL,
  UNIQUE (load_id, side, reference));
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, load_id INTEGER NOT NULL REFERENCES loads(id), at TEXT NOT NULL,
  actor TEXT NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY, load_id INTEGER NOT NULL REFERENCES loads(id), kind TEXT NOT NULL,
  note TEXT NOT NULL, opened_on TEXT NOT NULL, resolved_on TEXT, resolution TEXT);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, load_id INTEGER REFERENCES loads(id),
  payload TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT NOT NULL, decided_at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, approval_id INTEGER NOT NULL REFERENCES approvals(id), recipient TEXT NOT NULL,
  subject TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, sent_at TEXT);
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL, name TEXT NOT NULL, country TEXT NOT NULL, region TEXT, city TEXT,
  address TEXT, website TEXT, phone TEXT, products TEXT, volume INTEGER NOT NULL, volume_unit TEXT NOT NULL,
  source TEXT NOT NULL, status TEXT NOT NULL, added_on TEXT NOT NULL, UNIQUE (key, country));
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL REFERENCES leads(id), name TEXT NOT NULL, title TEXT NOT NULL,
  email TEXT, phone TEXT NOT NULL, basis TEXT NOT NULL, source TEXT NOT NULL, added_on TEXT NOT NULL,
  UNIQUE (lead_id, email));
CREATE TABLE IF NOT EXISTS outreach (
  approval_id INTEGER PRIMARY KEY REFERENCES approvals(id), lead_id INTEGER NOT NULL REFERENCES leads(id),
  contact_id INTEGER NOT NULL REFERENCES contacts(id), approved_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lead_events (
  id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL REFERENCES leads(id), at TEXT NOT NULL, kind TEXT NOT NULL,
  note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS do_not_contact (value TEXT PRIMARY KEY, reason TEXT NOT NULL, added_on TEXT NOT NULL);
"""

FIRM_TEMPLATE = {
    "name": "Your Brokerage Inc.",
    "address": "",
    "phone": "",
    "reply_email": "",
    "country": "US",
    "region": "",
    "us_broker_authority": "",
    "us_bond_or_trust_active": False,
    "ontario_trust_account": False,
    "quebec_intermediary_registration": False,
    "usd_cad": None,
    "usd_cad_as_of": None,
    "target_margin_pct": 15,
    "minimum_margin_pct": 8,
    "min_auto_liability": 1000000,
    "min_cargo_insurance": 100000,
    "carrier_verification_days": 7,
    "canadian_tax_pct_by_destination": {},
}


def load_firm(path: Path) -> dict:
    if not path.exists():
        raise OfficeError(f"No firm settings at {path}. Run `broker init` first")
    try:
        saved = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise OfficeError(f"{path} is not valid JSON: {error}") from None
    unknown = saved.keys() - FIRM_TEMPLATE.keys()
    if unknown:
        raise OfficeError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    return FIRM_TEMPLATE | saved


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        """All or nothing, and one writer at a time across processes."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def all(self, sql, *args) -> list[dict]:
        return [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def insert(self, table: str, **values) -> int:
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        return self.db.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())
        ).lastrowid

    def update(self, table: str, row_id: int, **values) -> None:
        columns = ", ".join(f"{name} = ?" for name in values)
        self.db.execute(f"UPDATE {table} SET {columns} WHERE id = ?", (*values.values(), row_id))
