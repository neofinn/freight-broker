"""Leads, the people to contact, and cold email that follows CAN-SPAM and Canada's anti-spam law (CASL)."""

import re
from datetime import date, timedelta

from .leads import is_freight_company
from .money import OfficeError

# How the firm came to have an address. Canada needs consent, and only some of these give it.
BASES = {
    "published": "published by the company for business contact",
    "gave_it_to_us": "given to the firm by the person",
    "existing_relationship": "existing business relationship",
    "public_record": "listed for the company in a government record",
    "data_provider": "bought or looked up from a data provider",
}
CANADIAN_BASES = ("published", "gave_it_to_us", "existing_relationship")
OUTCOMES = ("interested", "not_now", "not_interested")
MAX_EMAILS = 3
DAYS_BETWEEN = 5
EMAIL = re.compile(r"[^@\s<>,;]+@[a-z0-9-]+(\.[a-z0-9-]+)+", re.I)
SUFFIX = re.compile(r"\b(inc|incorporated|ltd|limited|llc|corp|corporation|co|company|ltee|ulc|lp|enr)\b", re.I)


def company_key(name: str) -> str:
    plain = re.sub(r"[^a-z0-9 ]", "", name.lower().replace("&", " and "))
    return " ".join(SUFFIX.sub(" ", plain).split()) or plain.strip()


def email_address(value: str) -> str:
    value = (value or "").strip().lower()
    if not EMAIL.fullmatch(value):
        raise OfficeError(f"{value!r} is not an email address")
    return value


class Sales:
    """The sales half of the office. Office supplies the store, the firm settings and the approval steps."""

    # ---- Reading -------------------------------------------------------------------------

    def lead(self, lead_id: int) -> dict:
        row = self.store.one("SELECT * FROM leads WHERE id = ?", lead_id)
        if not row:
            raise OfficeError(f"There is no lead {lead_id}")
        return row

    def list_leads(self, status: str | None = None, limit: int = 25) -> list[dict]:
        """Biggest first within each kind of volume, taking turns, because trucks and dollars cannot be compared."""
        return self.store.all(
            "SELECT l.id AS lead_id, l.name, l.country, l.region, l.status, l.products, l.volume, l.volume_unit, "
            "l.website, (SELECT COUNT(*) FROM contacts c WHERE c.lead_id = l.id) AS contacts FROM leads l "
            "WHERE ? IS NULL OR l.status = ? "
            "ORDER BY RANK() OVER (PARTITION BY l.volume_unit ORDER BY l.volume DESC), l.name LIMIT ?", status, status, limit)

    def lead_file(self, lead_id: int) -> dict:
        lead = self.lead(lead_id)
        people = self.store.all("SELECT * FROM contacts WHERE lead_id = ? ORDER BY id", lead_id)
        for person in people:
            person["may_email"] = not (problems := self._contact_blocks(lead, person))
            person["problems"] = problems
        return lead | {
            "contacts": people,
            "history": self.store.all("SELECT at, kind, note FROM lead_events WHERE lead_id = ? ORDER BY id", lead_id)}

    def follow_ups(self) -> list[dict]:
        """Leads emailed a while ago that never answered."""
        due = (self.today - timedelta(days=DAYS_BETWEEN)).isoformat()
        return self.store.all(
            "SELECT l.id AS lead_id, l.name, MAX(o.approved_on) AS last_email, COUNT(*) AS emails FROM leads l "
            "JOIN outreach o ON o.lead_id = l.id WHERE l.status = 'contacted' GROUP BY l.id "
            "HAVING MAX(o.approved_on) <= ? AND COUNT(*) < ?", due, MAX_EMAILS)

    # ---- Work agents may do --------------------------------------------------------------

    def add_contact(self, lead_id: int, name: str, title: str, email: str, phone: str, basis: str, source: str) -> int:
        """Record a person at a lead, and how the firm got their details."""
        lead = self.lead(lead_id)
        if basis not in BASES:
            raise OfficeError(f"basis must be one of {', '.join(BASES)}")
        source = (source or "").strip()
        if not source:
            raise OfficeError("source is required: say where these details came from")
        if basis == "published" and not re.match(r"https?://\S+\.\S+", source):
            raise OfficeError("A published address needs the web page it is published on as its source")
        email = email_address(email) if email else None
        if not email and not (phone or "").strip():
            raise OfficeError("Give an email address or a phone number")
        facts = {"name": (name or "").strip(), "title": (title or "").strip(), "phone": (phone or "").strip(),
                 "basis": basis, "source": source}
        same = email and self.store.one("SELECT id FROM contacts WHERE lead_id = ? AND email = ?", lead["id"], email)
        if same:
            self.store.update("contacts", same["id"], **facts)
            return same["id"]
        return self.store.insert("contacts", lead_id=lead["id"], email=email, added_on=self.today.isoformat(), **facts)

    def request_outreach(self, lead_id: int, contact_id: int, subject: str, body: str) -> dict:
        payload = {"lead_id": lead_id, "contact_id": contact_id, "subject": (subject or "").strip(),
                   "body": (body or "").strip()}
        for row in self.approvals():
            if row["kind"] == "outreach" and row["payload"]["lead_id"] == lead_id and row["payload"] != payload:
                raise OfficeError(f"Approval {row['id']} is already waiting for an email to this lead")
        return self._request("outreach", None, payload)

    def log_reply(self, lead_id: int, outcome: str, note: str) -> None:
        """What a lead said back."""
        if outcome not in OUTCOMES:
            raise OfficeError(f"outcome must be one of {', '.join(OUTCOMES)}")
        with self.store.transaction():
            self.lead(lead_id)
            self.store.update("leads", lead_id, status=outcome)
            self._lead_event(lead_id, outcome, note)

    def opt_out(self, address: str, reason: str) -> None:
        """Never email this address, or this whole company if given a domain, again. Drops anything still unsent."""
        value = (address or "").strip().lower().lstrip("@")
        if "@" in value:
            value = email_address(value)
        elif not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", value):
            raise OfficeError(f"{address!r} is not an email address or a company domain")
        with self.store.transaction():
            self.store.db.execute("INSERT OR IGNORE INTO do_not_contact VALUES (?, ?, ?)",
                                  (value, reason, self.today.isoformat()))
            for row in self.store.all("SELECT o.id, o.recipient FROM outbox o JOIN outreach r USING (approval_id) "
                                      "WHERE o.sent_at IS NULL"):
                if self._opted_out(row["recipient"]):
                    self.store.db.execute("DELETE FROM outbox WHERE id = ?", (row["id"],))

    # ---- Rules ---------------------------------------------------------------------------

    def _opted_out(self, email: str) -> bool:
        domain = email.split("@")[1]
        parents = [domain.split(".", n)[-1] for n in range(domain.count("."))]
        marks = ", ".join("?" * (len(parents) + 1))
        return bool(self.store.one(f"SELECT value FROM do_not_contact WHERE value IN ({marks})", email, *parents))

    def _contact_blocks(self, lead, contact) -> list[str]:
        if not contact["email"]:
            return ["No email address, only a phone number"]
        blocks = []
        if self._opted_out(contact["email"]):
            blocks.append("They asked not to be contacted")
        if lead["status"] in ("not_interested", "customer"):
            blocks.append(f"This lead is marked {lead['status']}")
        if (lead["country"] == "CA" or contact["email"].endswith(".ca")) and contact["basis"] not in CANADIAN_BASES:
            blocks.append("Canadian law needs consent, and an address from a data provider or government list gives none. "
                          "Find one the company publishes, or phone them")
        sent = self.store.all("SELECT approved_on FROM outreach WHERE contact_id = ? ORDER BY approved_on", contact["id"])
        if len(sent) >= MAX_EMAILS:
            blocks.append(f"Already emailed {MAX_EMAILS} times")
        elif sent and (self.today - date.fromisoformat(sent[-1]["approved_on"])).days < DAYS_BETWEEN:
            blocks.append(f"Emailed on {sent[-1]['approved_on']}: wait {DAYS_BETWEEN} days between emails")
        return blocks

    def _outreach_text(self, p) -> str:
        firm = self.firm
        contact = ", ".join(part for part in (firm["phone"], firm["reply_email"]) if part)
        return (f"{p['body']}\n\n--\n{firm['name']}\n{firm['address']}\n{contact}\n"
                f"This is a business advertisement from {firm['name']}. To stop these emails, reply STOP and we will "
                "remove you.")

    def _check_outreach(self, load, p):
        lead = self.lead(p["lead_id"])
        contact = self.store.one("SELECT * FROM contacts WHERE id = ? AND lead_id = ?", p["contact_id"], lead["id"])
        if not contact:
            return [f"Lead {lead['id']} has no contact {p['contact_id']}"], [], ""
        blocks = self._contact_blocks(lead, contact)
        if not self.firm["address"] or not self.firm["reply_email"]:
            blocks.append("Marketing email must carry the firm's mailing address and a reply address "
                          "(address and reply_email in firm.json)")
        if not p["subject"] or not p["body"]:
            blocks.append("The email needs a subject and a body")
        if re.search(r"\[[A-Za-z][^\]]*\]|\{\{|<[a-z_ ]+>", p["subject"] + p["body"], re.I):
            blocks.append("The email still has a blank to fill in")
        warnings = []
        if is_freight_company(lead["name"]):
            warnings.append("This looks like another freight company")
        summary = (f"Email {contact['name'] or 'the contact'}{', ' + contact['title'] if contact['title'] else ''} at "
                   f"{lead['name']} <{contact['email']}>\nAddress {BASES[contact['basis']]}: {contact['source']}\n"
                   f"Subject: {p['subject']}\n\n{self._outreach_text(p)}")
        return blocks, warnings, summary

    def _do_outreach(self, load, p, approval_id):
        contact = self.store.one("SELECT * FROM contacts WHERE id = ?", p["contact_id"])
        self.store.insert("outreach", lead_id=p["lead_id"], contact_id=contact["id"], approval_id=approval_id,
                          approved_on=self.today.isoformat())
        if self.lead(p["lead_id"])["status"] in ("new", "not_now"):
            self.store.update("leads", p["lead_id"], status="contacted")
        self._lead_event(p["lead_id"], "email", f"To {contact['email']}: {p['subject']}")
        self._outbox(approval_id, contact["email"], p["subject"], self._outreach_text(p))

    # ---- Only a person -------------------------------------------------------------------

    def save_leads(self, found: list[dict]) -> tuple[int, int]:
        """Add leads, or refresh the ones already known without touching their status. Returns (added, updated)."""
        added = updated = 0
        with self.store.transaction():
            for given in found:
                facts = {name: given.get(name) or None for name in
                         ("region", "city", "address", "website", "phone", "products")}
                facts |= {"volume": given["volume"], "volume_unit": given["volume_unit"], "source": given["source"]}
                key = company_key(given["name"])
                known = self.store.one("SELECT id FROM leads WHERE key = ? AND country = ?", key, given["country"])
                if known:
                    lead_id = known["id"]
                    self.store.update("leads", lead_id, **{k: v for k, v in facts.items() if v is not None})
                    updated += 1
                else:
                    lead_id = self.store.insert("leads", key=key, name=given["name"].strip(), country=given["country"],
                                                status="new", added_on=self.today.isoformat(), **facts)
                    added += 1
                for person in given.get("contacts", ()):
                    if EMAIL.fullmatch(person["email"]):
                        self.add_contact(lead_id, person["name"], person["title"], person["email"], person["phone"],
                                         "public_record", given["source"])
                for email in given.get("emails", ()):
                    if EMAIL.fullmatch(email) and not self.store.one(
                            "SELECT id FROM contacts WHERE lead_id = ? AND email = ?", lead_id, email.lower()):
                        self.add_contact(lead_id, "", "", email, "", "data_provider", given["source"])
        return added, updated

    def save_contacts(self, rows: list[dict]) -> tuple[int, list[str]]:
        """Contacts from a CSV with company, name, title, email, phone, basis and source. Returns (saved, problems)."""
        saved, problems = 0, []
        for number, row in enumerate(rows, start=2):
            leads = self.store.all("SELECT id FROM leads WHERE key = ?", company_key(row.get("company", "")))
            try:
                if len(leads) != 1:
                    raise OfficeError(f"{'no lead' if not leads else 'more than one lead'} named {row.get('company')!r}")
                self.add_contact(leads[0]["id"], row.get("name"), row.get("title"), row.get("email"), row.get("phone"),
                                 row.get("basis") or "data_provider", row.get("source") or "")
                saved += 1
            except OfficeError as error:
                problems.append(f"Row {number}: {error}")
        return saved, problems

    def won(self, lead_id: int, note: str) -> None:
        with self.store.transaction():
            self.lead(lead_id)
            self.store.update("leads", lead_id, status="customer")
            self._lead_event(lead_id, "customer", note)

    def _lead_event(self, lead_id, kind, note) -> None:
        self.store.insert("lead_events", lead_id=lead_id, at=self._now(), kind=kind, note=note)
