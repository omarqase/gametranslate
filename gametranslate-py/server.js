'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const storage = require('node-persist');

const PORT = Number(process.env.PORT || 3000);
const HOST = process.env.HOST || '127.0.0.1';
const CLIENT_ID = process.env.GOOGLE_CLIENT_ID ||
  '998854602596-v3tetj5o3i4687i2kdnnvaft4gqfe3ab.apps.googleusercontent.com';
const ADMIN_SECRET = process.env.ADMIN_SECRET || '';

const PLANS = {
  free: { name: 'Free', quota: 1000, monthly: false, multilingual: false },
  plus: { name: 'Plus', quota: 5000000, monthly: true, multilingual: false },
  pro: { name: 'Pro', quota: 100000000, monthly: true, multilingual: true },
};

const ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
const claiming = new Set();
const lockedUsers = new Set();

function genCode() {
  const bytes = crypto.randomBytes(8);
  let value = '';
  for (const byte of bytes) value += ALPHABET[byte % ALPHABET.length];
  return 'GT-' + value.slice(0, 4) + '-' + value.slice(4);
}

async function uniqueCode() {
  for (;;) {
    const code = genCode();
    if (!(await storage.getItem('code:' + code))) return code;
  }
}

function currentPeriod() {
  const now = new Date();
  return now.getUTCFullYear() + '-' + String(now.getUTCMonth() + 1).padStart(2, '0');
}

function nextPeriodAt() {
  const now = new Date();
  return Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 1);
}

function normalizeCode(value) {
  return String(value || '').trim().toUpperCase();
}

function publicLicense(user) {
  const plan = PLANS[user.plan] || PLANS.free;
  return {
    valid: true,
    plan: user.plan,
    planName: plan.name,
    quota: user.quota,
    wordsLeft: user.wordsLeft,
    monthly: plan.monthly,
    multilingual: plan.multilingual,
    periodKey: user.periodKey || null,
    periodEndsAt: plan.monthly ? nextPeriodAt() : null,
    expiresAt: user.expiresAt || null,
  };
}

function migrateUser(user) {
  if (!user) return user;
  let changed = false;

  // Compatibility with the earlier LocalPlay server schema.
  if (!PLANS[user.plan]) {
    user.plan = 'free';
    user.quota = PLANS.free.quota;
    user.wordsLeft = Number.isFinite(Number(user.wordsLeft))
      ? Math.max(0, Math.min(PLANS.free.quota, Math.floor(Number(user.wordsLeft))))
      : PLANS.free.quota;
    user.periodKey = null;
    changed = true;
  }
  if (!Object.prototype.hasOwnProperty.call(user, 'deviceId')) {
    user.deviceId = null;
    changed = true;
  }
  if (!Object.prototype.hasOwnProperty.call(user, 'expiresAt')) {
    user.expiresAt = null;
    changed = true;
  }
  return changed ? user : user;
}

async function getUserByCode(code) {
  const sub = await storage.getItem('code:' + normalizeCode(code));
  if (!sub) return null;
  const user = await storage.getItem('user:' + sub);
  if (!user) return null;
  const migrated = migrateUser(user);
  await storage.setItem('user:' + sub, migrated);
  return migrated;
}

function expired(user) {
  return Boolean(user.expiresAt && Date.now() >= user.expiresAt);
}

async function refreshMonthlyBalance(user) {
  if (!PLANS[user.plan] || !PLANS[user.plan].monthly) return false;
  const period = currentPeriod();
  if (user.periodKey !== period) {
    user.periodKey = period;
    user.wordsLeft = user.quota;
    return true;
  }
  return false;
}

async function verifyGoogle(idToken) {
  const response = await fetch(
    'https://oauth2.googleapis.com/tokeninfo?id_token=' + encodeURIComponent(idToken)
  );
  if (!response.ok) throw new Error('invalid token');
  const profile = await response.json();
  if (profile.aud !== CLIENT_ID) throw new Error('wrong audience');
  if (!['accounts.google.com', 'https://accounts.google.com'].includes(profile.iss)) {
    throw new Error('wrong issuer');
  }
  if (String(profile.email_verified) !== 'true') throw new Error('email not verified');
  return {
    sub: String(profile.sub),
    email: String(profile.email || ''),
    name: String(profile.name || ''),
  };
}

function send(res, status, data) {
  const headers = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization',
    'Cache-Control': 'no-store',
    'Content-Type': 'application/json; charset=utf-8',
  };
  if (status === 204) {
    res.writeHead(204, headers);
    return res.end();
  }
  res.writeHead(status, headers);
  res.end(JSON.stringify(data));
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let body = '';
    req.on('data', chunk => {
      body += chunk;
      if (body.length > 100000) {
        reject(new Error('request too large'));
        req.destroy();
      }
    });
    req.on('end', () => {
      try {
        resolve(body ? JSON.parse(body) : {});
      } catch {
        reject(new Error('invalid JSON'));
      }
    });
    req.on('error', reject);
  });
}

function adminAuthorized(req) {
  if (!ADMIN_SECRET) return false;
  const received = String(req.headers.authorization || '').replace(/^Bearer\s+/i, '');
  const a = Buffer.from(received);
  const b = Buffer.from(ADMIN_SECRET);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

async function issueLicense(planName, durationDays) {
  const plan = PLANS[planName];
  if (!plan || planName === 'free') throw new Error('Only Plus and Pro codes can be generated by admin');
  const code = await uniqueCode();
  const sub = 'license:' + crypto.randomUUID();
  const user = {
    sub,
    code,
    email: '',
    name: '',
    plan: planName,
    quota: plan.quota,
    wordsLeft: plan.quota,
    periodKey: currentPeriod(),
    createdAt: Date.now(),
    durationDays,
    activatedAt: null,
    expiresAt: null,
    deviceId: null,
  };
  await storage.setItem('user:' + sub, user);
  await storage.setItem('code:' + code, sub);
  return { code, plan: planName, quota: plan.quota, durationDays, activationRequired: true };
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, 'http://' + HOST + ':' + PORT);
    if (req.method === 'OPTIONS') return send(res, 204, {});

    if (url.pathname === '/api/config' && req.method === 'GET') {
      return send(res, 200, { googleClientId: CLIENT_ID });
    }

    // One lifetime Free allocation per verified Google account.
    if (url.pathname === '/api/claim-code' && req.method === 'POST') {
      const { credential } = await readBody(req);
      if (!credential) return send(res, 400, { error: 'missing credential' });

      let google;
      try {
        google = await verifyGoogle(credential);
      } catch (error) {
        return send(res, 401, { error: 'تعذر التحقق من حساب Google.' });
      }

      if (claiming.has(google.sub)) return send(res, 429, { error: 'الطلب قيد التنفيذ، حاول مجدداً.' });
      claiming.add(google.sub);
      try {
        let user = await storage.getItem('user:' + google.sub);
        const existing = Boolean(user);
        if (user) {
          user = migrateUser(user);
          await storage.setItem('user:' + google.sub, user);
        }

        if (!user) {
          const code = await uniqueCode();
          user = {
            sub: google.sub,
            email: google.email,
            name: google.name,
            code,
            plan: 'free',
            quota: PLANS.free.quota,
            wordsLeft: PLANS.free.quota,
            periodKey: null,
            createdAt: Date.now(),
            expiresAt: null,
            deviceId: null,
          };
          await storage.setItem('user:' + google.sub, user);
          await storage.setItem('code:' + code, google.sub);
          console.log('Issued one Free grant for', google.email);
        }

        return send(res, 200, {
          code: user.code,
          wordsLeft: user.wordsLeft,
          quota: user.quota,
          plan: user.plan,
          existing,
        });
      } finally {
        claiming.delete(google.sub);
      }
    }

    // Desktop: bind a license to one installation. Reactivation on the same
    // installation is allowed and never refills the balance.
    if (url.pathname === '/api/activate-code' && req.method === 'POST') {
      const { code: rawCode, deviceId } = await readBody(req);
      const code = normalizeCode(rawCode);
      const device = String(deviceId || '').trim();
      if (!code || !device) return send(res, 400, { error: 'أدخل المفتاح ومعرّف الجهاز.' });

      const sub = await storage.getItem('code:' + code);
      let user = sub && await storage.getItem('user:' + sub);
      if (!user) return send(res, 404, { error: 'المفتاح غير صحيح.' });
      user = migrateUser(user);
      if (expired(user)) return send(res, 403, { error: 'انتهت صلاحية الاشتراك.' });
      if (user.deviceId && user.deviceId !== device) {
        return send(res, 409, { error: 'هذا المفتاح مفعّل على جهاز آخر.' });
      }
      if (!user.deviceId) {
        user.deviceId = device;
        if (user.plan !== "free" && !user.activatedAt) {
          user.activatedAt = Date.now();
          user.expiresAt = user.activatedAt + Number(user.durationDays || 30) * 24 * 60 * 60 * 1000;
          user.periodKey = currentPeriod();
          user.wordsLeft = user.quota;
        }
      }

      await refreshMonthlyBalance(user);
      await storage.setItem('user:' + sub, user);
      return send(res, 200, publicLicense(user));
    }

    // Backward-compatible status endpoint.
    if (url.pathname === '/api/verify-code' && req.method === 'GET') {
      const code = normalizeCode(url.searchParams.get('code'));
      const deviceId = String(url.searchParams.get('deviceId') || '').trim();
      const user = await getUserByCode(code);
      if (!user || expired(user)) return send(res, 200, { valid: false });
      if (deviceId && user.deviceId && deviceId !== user.deviceId) {
        return send(res, 200, { valid: false, error: 'مفتاح مفعّل على جهاز آخر.' });
      }
      if (await refreshMonthlyBalance(user)) await storage.setItem('user:' + user.sub, user);
      return send(res, 200, publicLicense(user));
    }

    // Deduct only after the app has translated a source line successfully.
    if (url.pathname === '/api/consume' && req.method === 'POST') {
      const { code: rawCode, deviceId, words } = await readBody(req);
      const code = normalizeCode(rawCode);
      const device = String(deviceId || '').trim();
      const count = Math.floor(Number(words));
      if (!code || !device || !Number.isSafeInteger(count) || count < 1 || count > 10000) {
        return send(res, 400, { error: 'بيانات خصم الكلمات غير صحيحة.' });
      }

      const sub = await storage.getItem('code:' + code);
      if (!sub) return send(res, 404, { error: 'المفتاح غير معروف.' });
      if (lockedUsers.has(sub)) return send(res, 429, { error: 'انتظر لحظة ثم حاول مجدداً.' });

      lockedUsers.add(sub);
      try {
        // Read the latest persisted user record only after acquiring the lock.
        const user = await storage.getItem('user:' + sub);
        if (!user) return send(res, 404, { error: 'المفتاح غير معروف.' });
        if (expired(user)) return send(res, 403, { error: 'انتهت صلاحية الاشتراك.' });
        if (!user.deviceId || user.deviceId !== device) {
          return send(res, 403, { error: 'المفتاح غير مفعّل على هذا الجهاز.' });
        }

        await refreshMonthlyBalance(user);
        if (user.wordsLeft < count) {
          await storage.setItem('user:' + sub, user);
          return send(res, 402, {
            error: 'انتهى رصيد الكلمات.',
            wordsLeft: user.wordsLeft,
            plan: user.plan,
          });
        }

        user.wordsLeft -= count;
        user.lastUsedAt = Date.now();
        await storage.setItem('user:' + sub, user);
        return send(res, 200, {
          wordsLeft: user.wordsLeft,
          quota: user.quota,
          plan: user.plan,
          periodEndsAt: PLANS[user.plan].monthly ? nextPeriodAt() : null,
        });
      } finally {
        lockedUsers.delete(sub);
      }
    }

    // Create paid license codes only after payment has been confirmed.
    if (url.pathname === '/api/admin/create-code' && req.method === 'POST') {
      if (!adminAuthorized(req)) return send(res, 401, { error: 'غير مصرح.' });
      const { plan, days } = await readBody(req);
      const requestedDays = Number(days || 30);
      const duration = Number.isFinite(requestedDays) ? Math.max(1, Math.min(366, Math.floor(requestedDays))) : 30;
      try {
        const result = await issueLicense(String(plan || '').toLowerCase(), duration);
        console.log('Admin created', result.plan, 'license');
        return send(res, 201, result);
      } catch (error) {
        return send(res, 400, { error: error.message });
      }
    }

    // Extend an existing paid subscription after renewal/payment.
    if (url.pathname === '/api/admin/extend-code' && req.method === 'POST') {
      if (!adminAuthorized(req)) return send(res, 401, { error: 'غير مصرح.' });
      const { code: rawCode, days } = await readBody(req);
      const code = normalizeCode(rawCode);
      const requestedDays = Number(days || 30);
      const duration = Number.isFinite(requestedDays) ? Math.max(1, Math.min(366, Math.floor(requestedDays))) : 30;
      const user = await getUserByCode(code);
      if (!user || !['plus', 'pro'].includes(user.plan)) {
        return send(res, 404, { error: 'اشتراك Plus/Pro غير موجود.' });
      }
      user.expiresAt = Math.max(Date.now(), Number(user.expiresAt || 0)) + duration * 24 * 60 * 60 * 1000;
      await storage.setItem('user:' + user.sub, user);
      return send(res, 200, { plan: user.plan, expiresAt: user.expiresAt });
    }

    if (req.method === 'GET' && url.pathname === '/') {
      const indexPath = path.join(__dirname, 'index.html');
      if (!fs.existsSync(indexPath)) {
        return send(res, 200, { service: 'GameTranslate licensing server', status: 'running' });
      }
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      return fs.createReadStream(indexPath).pipe(res);
    }

    return send(res, 404, { error: 'Not found' });
  } catch (error) {
    console.error(error);
    if (!res.headersSent) send(res, 500, { error: 'server error' });
    else res.end();
  }
});

(async () => {
  await storage.init({ dir: path.join(__dirname, 'data') });
  server.listen(PORT, HOST, () => {
    console.log('GameTranslate license server running at http://' + HOST + ':' + PORT);
    if (!ADMIN_SECRET) console.log('WARNING: ADMIN_SECRET is not set; paid-code admin endpoints are disabled.');
  });
})();
