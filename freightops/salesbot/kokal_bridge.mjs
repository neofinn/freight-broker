// Runs inside FreightOps's own copy of Kokal CRM (node --import), so prospects are saved with the CRM's own code.
// Listens on localhost only. salesbot/kokal.py posts the shippers FreightOps found and who opted out, and reads back
// which companies became customers and who unsubscribed.
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const load = (file) => import(pathToFileURL(path.resolve('src', file)));
const { all, get, run, tx, logEvent } = await load('db.js');
const { upsertContact } = await load('import/importer.js');
const { companyNameKey, emailDomain, FREE_DOMAINS } = await load('util.js');
const { convertCompany } = await load('team.js');
const { queueCompany, pushTms } = await load('tms.js');

const FIELDS = ['name', 'phone', 'industry', 'size', 'location', 'notes'];
const ID = "json_extract(extra, '$.freightops.id')";

function saveCompany(p) {
  let co = get(`SELECT * FROM companies WHERE ${ID} = ?`, p.id)
    || get(`SELECT * FROM companies WHERE name_key = ? AND ${ID} IS NULL ORDER BY id LIMIT 1`, companyNameKey(p.name));
  if (!co) {
    const r = run('INSERT INTO companies (name, name_key) VALUES (?, ?)', p.name, companyNameKey(p.name));
    co = get('SELECT * FROM companies WHERE id = ?', Number(r.lastInsertRowid));
  }
  const extra = JSON.parse(co.extra || '{}');
  const before = extra.freightops?.sent || {};
  const set = {};
  for (const f of FIELDS) {   // what a person changed in the CRM stays as they left it
    if (p[f] && p[f] !== co[f] && (!co[f] || co[f] === before[f])) set[f] = p[f];
  }
  const domain = emailDomain(p.email);
  if (!co.domain && domain && !FREE_DOMAINS.has(domain) && !get('SELECT 1 FROM companies WHERE domain = ?', domain)) set.domain = domain;
  if (set.name) set.name_key = companyNameKey(set.name);
  if (set.location && co.timezone_from !== 'manual') set.timezone = null;   // worked out again from the new location
  extra.freightops = { id: p.id, sent: Object.fromEntries(FIELDS.map((f) => [f, p[f]])) };
  set.extra = JSON.stringify(extra);
  run(`UPDATE companies SET ${Object.keys(set).map((k) => `${k} = ?`).join(', ')}, updated_at = datetime('now') WHERE id = ?`, ...Object.values(set), co.id);
  return co;
}

function saveProspect(p) {
  const co = saveCompany(p);
  if (p.email) {
    const r = upsertContact({ email: p.email, contact: { full_name: p.contact, title: p.title, phone: p.phone, location: p.location } }, { source: 'FreightOps' });
    if (r.created) run('UPDATE contacts SET company_id = ? WHERE id = ?', co.id, r.id);
    if (r.id && p.status === 'qualified' && run("UPDATE contacts SET status = 'interested' WHERE id = ? AND status = 'new'", r.id).changes) {
      logEvent('status_changed', { contactId: r.id, detail: 'interested, from FreightOps' });
    }
  }
  if (p.status === 'won' && co.stage === 'lead') convertCompany(co.id);
  else queueCompany(co.id, 'company.updated');   // only sent for active accounts
}

/** An email address, or a whole company by its domain. */
function stop(value) {
  const emails = value.includes('@') ? [value]
    : all("SELECT email FROM contacts WHERE lower(email) LIKE ? OR lower(email) LIKE ?", `%@${value}`, `%.${value}`).map((c) => c.email);
  for (const email of emails) {
    run("INSERT OR IGNORE INTO suppressions (email, reason) VALUES (?, 'do_not_contact')", email);
    run("UPDATE contacts SET status = 'do_not_contact' WHERE email = ? AND status NOT IN ('unsubscribed', 'bounced')", email);
    run("UPDATE messages SET status = 'cancelled', label = 'cancelled', error = 'Cancelled: opted out in FreightOps' WHERE status = 'queued' AND to_email = ? COLLATE NOCASE", email);
  }
}

http.createServer((req, res) => {
  let raw = '';
  req.setEncoding('utf8');
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    res.setHeader('content-type', 'application/json');
    try {
      const body = JSON.parse(raw);
      tx(() => { body.prospects.forEach(saveProspect); body.stops.forEach(stop); });
      pushTms().catch((e) => console.error(`[tms] ${e.message}`));
      res.end(JSON.stringify({
        customers: all(`SELECT ${ID} id FROM companies WHERE stage = 'active' AND ${ID} IS NOT NULL`).map((r) => r.id),
        stops: all("SELECT email FROM suppressions WHERE reason NOT LIKE '%bounce%' AND reason != 'blocked'").map((r) => r.email),
      }));
    } catch (e) { console.error('[freightops]', e); res.statusCode = 500; res.end(JSON.stringify({ error: e.message })); }
  });
}).listen(Number(process.env.BRIDGE_PORT), '127.0.0.1').unref();
