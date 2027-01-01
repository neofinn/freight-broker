// Runs inside FreightOps's own copy of Kokal CRM (node --import), so prospects are saved with the CRM's own code.
// Listens on localhost only. salesbot/kokal.py posts the shippers FreightOps found and who opted out, and reads back
// which companies became customers and who unsubscribed. POST /settings takes what FreightOps's Settings share.
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const load = (file) => import(pathToFileURL(path.resolve('src', file)));
const { all, get, run, tx, logEvent, setSettings } = await load('db.js');
const { upsertContact } = await load('import/importer.js');
const { companyNameKey, emailDomain, FREE_DOMAINS } = await load('util.js');
const { convertCompany } = await load('team.js');
const { queueCompany, pushTms } = await load('tms.js');
const { encrypt } = await load('crypto.js');
const { SERVICES, isClaudeModel, disconnect } = await load('ai/llm.js');
const { resetPacing } = await load('mail/queue.js');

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

// What FreightOps set up here, so that clearing it there never touches anything else.
const mine = (key) => get('SELECT value FROM settings WHERE key = ?', key)?.value;
const keep = (key, value) => run('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', key, value);

function shareAi(ai) {
  if (ai?.keep) return;
  if (!ai) {
    if (mine('freightops_ai')) { disconnect(); run("DELETE FROM settings WHERE key = 'freightops_ai'"); }
    return;
  }
  const svc = SERVICES.find((s) => s.id === ai.service);
  const claude = ai.service === 'anthropic' || (ai.service === 'scalemax' && isClaudeModel(ai.model));
  const baseUrl = claude ? (ai.base.replace(/\/v1$/, '') || null) : ai.base || svc.baseUrl;
  setSettings({ ai_service: svc.id, ai_key: encrypt(ai.key), ai_model: ai.model, ai_balance: '', ai_key_type: '',
    ai_models: JSON.stringify([{ id: ai.model, kind: claude ? 'anthropic' : 'openai_compatible', baseUrl }]) });
  keep('freightops_ai', '1');
}

/** One mailbox, two rows: the CRM answers people from a 'main' one and runs campaigns from an 'outreach' one. */
function shareMail(mail) {
  for (const role of ['outreach', 'main']) {
    const key = `freightops_${role}`;
    const old = get('SELECT * FROM mail_accounts WHERE id = ?', Number(mine(key) || 0));
    if (!mail) { if (old) run('UPDATE mail_accounts SET active = 0 WHERE id = ?', old.id); continue; }
    const { smtp_pass, ...v } = { ...mail, name: `FreightOps (${role === 'main' ? 'replies' : 'campaigns'})`, role, transport: 'smtp' };
    if (role === 'main' || !v.imap_host) v.imap_host = null;   // read once, by the campaigns row
    for (const k of ['from_name', 'smtp_user']) v[k] ||= null;
    v.smtp_pass = smtp_pass ? encrypt(smtp_pass) : null;
    if (!old) {
      const keys = Object.keys(v);
      const r = run(`INSERT INTO mail_accounts (${keys.join(', ')}) VALUES (${keys.map(() => '?').join(', ')})`, ...Object.values(v));
      keep(key, String(r.lastInsertRowid));
      continue;
    }
    v.active = 1;
    if (v.imap_host !== old.imap_host || v.smtp_user !== old.smtp_user) Object.assign(v, { imap_last_uid: 0, imap_uidvalidity: null, imap_error: null });
    run(`UPDATE mail_accounts SET ${Object.keys(v).map((k) => `${k} = ?`).join(', ')} WHERE id = ?`, ...Object.values(v), old.id);
  }
  resetPacing();
}

http.createServer((req, res) => {
  let raw = '';
  req.setEncoding('utf8');
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    res.setHeader('content-type', 'application/json');
    try {
      const body = JSON.parse(raw);
      if (req.url === '/settings') {
        tx(() => { shareAi(body.ai); shareMail(body.mail); setSettings(body.company); });
        res.end('{"ok":true}');
        return;
      }
      tx(() => { body.prospects.forEach(saveProspect); body.stops.forEach(stop); });
      pushTms().catch((e) => console.error(`[tms] ${e.message}`));
      res.end(JSON.stringify({
        customers: all(`SELECT ${ID} id FROM companies WHERE stage = 'active' AND ${ID} IS NOT NULL`).map((r) => r.id),
        stops: all("SELECT email FROM suppressions WHERE reason NOT LIKE '%bounce%' AND reason != 'blocked'").map((r) => r.email),
      }));
    } catch (e) { console.error('[freightops]', e); res.statusCode = 500; res.end(JSON.stringify({ error: e.message })); }
  });
}).listen(Number(process.env.BRIDGE_PORT), '127.0.0.1').unref();
