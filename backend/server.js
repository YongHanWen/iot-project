// Backend: MQTT ingest -> validation -> PostgreSQL -> budget check -> Socket.IO push
//          + environment (temperature / humidity) ingest -> abnormal-condition flags
'use strict';

const fs = require('fs');
const path = require('path');
const http = require('http');
const express = require('express');
const mqtt = require('mqtt');
const { Pool } = require('pg');
const { Server } = require('socket.io');

const CFG = {
  port: Number(process.env.PORT || 3000),
  mqttUrl: process.env.MQTT_URL || 'mqtt://localhost:1883',
  dbUrl: process.env.DATABASE_URL || 'postgres://meter:meter_pass@localhost:5432/meters_db',
  minConfidence: Number(process.env.MIN_CONFIDENCE || 0.8),
  maxDeltaKwh: Number(process.env.MAX_DELTA_KWH || 1.0),   // per reading; larger => misread
  timeScale: Number(process.env.SIM_TIME_SCALE || 1),       // match simulator --time-scale
  tz: process.env.BUDGET_TZ || 'Asia/Taipei',
  powerWindow: Number(process.env.POWER_WINDOW || 6),       // readings used to estimate power
  envOfflineSec: Number(process.env.ENV_OFFLINE_SEC || 60),  // no env data this long => sensor offline
  readingGapSec: Number(process.env.READING_GAP_SEC || 60),  // no meter reading this long => OCR not reading
  stuckMin: Number(process.env.ENV_STUCK_MIN || 30),         // identical env values this long => sensor stuck
  envJoinSec: Number(process.env.ENV_JOIN_SEC || 30),       // link a meter reading to env data at most this far apart
};

const pool = new Pool({ connectionString: CFG.dbUrl });
const app = express();
const server = http.createServer(app);
const io = new Server(server);

app.use(express.json());
app.use(express.static(path.join(__dirname, 'public')));

// ---------- budget ----------
const edgeStatus = new Map();      // meter_id -> 'online' | 'offline' (retained MQTT)
io.on('connection', (sock) => {
  for (const [meter_id, status] of edgeStatus) sock.emit('edge_status', { meter_id, status });
});
const lastBudgetState = new Map(); // meter_id -> 'ok' | 'warning' | 'exceeded'

async function budgetStatus(meterId) {
  const { rows: [b] } = await pool.query('SELECT * FROM budgets WHERE meter_id = $1', [meterId]);
  if (!b) return null;
  const unit = b.period === 'monthly' ? 'month' : 'day';
  const { rows: [u] } = await pool.query(
    `SELECT COALESCE(SUM(delta_kwh), 0)::float AS used
       FROM readings
      WHERE meter_id = $1 AND is_valid
        AND ts >= (date_trunc($2, now() AT TIME ZONE $3) AT TIME ZONE $3)`,
    [meterId, unit, CFG.tz]);
  const limit = Number(b.limit_kwh);
  const pct = (u.used / limit) * 100;
  const state = pct >= 100 ? 'exceeded' : pct >= b.warn_pct ? 'warning' : 'ok';
  return {
    period: b.period, limit_kwh: limit, warn_pct: b.warn_pct,
    used_kwh: +u.used.toFixed(3), pct: +pct.toFixed(1),
    overage_kwh: +Math.max(0, u.used - limit).toFixed(3), state,
  };
}


// ---------- environment: temperature / humidity flags ----------
// Each flag is evaluated on every env message (or by the timer for 'sensor_offline').
// Active flags live in memory AND in env_events (raised_at / cleared_at), so a restart restores them.
const FLAG_INFO = {
  over_temp:    { icon: '🌡️', title: 'High temperature' },
  high_rh:      { icon: '💧', title: 'High humidity' },
  condensation: { icon: '❄️', title: 'Condensation risk' },
  rapid_rise:   { icon: '📈', title: 'Rapid temperature rise' },
  display_fog:  { icon: '🌫️', title: 'Meter unreadable in humid air' },
  sensor_stuck: { icon: '🔁', title: 'Sensor value stuck' },
  sensor_offline: { icon: '🔌', title: 'Sensor offline' },
};
const READING_FLAGS = ['over_temp', 'high_rh', 'condensation', 'rapid_rise', 'display_fog', 'sensor_stuck'];
const LEVEL_RANK = { warning: 1, alarm: 2 };
const envActive = new Map();   // meter_id -> Map(flag -> { level, message, since, eventId })
const lastEnvAt = new Map();   // meter_id -> Date of last env message
const lastReadingAt = new Map(); // meter_id -> Date of last meter reading (any, valid or not)

async function ensureEnvSchema() {
  // Same statements as the environment part of db/schema.sql, so an old database gets the new tables.
  const sql = fs.readFileSync(path.join(__dirname, '..', 'db', 'schema.sql'), 'utf8');
  const part = sql.slice(sql.indexOf('-- ---------- Environment'));
  await pool.query(part);
  const { rows } = await pool.query(
    'SELECT id, meter_id, flag, level, message, raised_at FROM env_events WHERE cleared_at IS NULL');
  for (const e of rows) {
    if (!envActive.has(e.meter_id)) envActive.set(e.meter_id, new Map());
    envActive.get(e.meter_id).set(e.flag, { level: e.level, message: e.message, since: e.raised_at, eventId: e.id });
  }
  console.log(`[env] tables ready, ${rows.length} open flag(s) restored`);
}

async function envLimits(meterId) {
  await pool.query('INSERT INTO env_limits (meter_id) VALUES ($1) ON CONFLICT DO NOTHING', [meterId]);
  const { rows: [l] } = await pool.query('SELECT * FROM env_limits WHERE meter_id = $1', [meterId]);
  for (const k of Object.keys(l)) if (k !== 'meter_id' && k !== 'updated_at') l[k] = Number(l[k]);
  return l;
}

// Dew point (°C), Magnus formula with the Alduchov & Eskridge (1996) coefficients. Same as edge/env_sensor.py.
const MAGNUS_A = 17.625, MAGNUS_B = 243.04;
function dewPoint(tempC, rh) {
  const g = Math.log(Math.max(rh, 0.1) / 100) + (MAGNUS_A * tempC) / (MAGNUS_B + tempC);
  return (MAGNUS_B * g) / (MAGNUS_A - g);
}

// Wilson 95% interval for k successes out of n
function wilson(k, n, z = 1.96) {
  if (!n) return [null, null];
  const p = k / n, d = 1 + (z * z) / n;
  const c = p + (z * z) / (2 * n), w = z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n));
  return [+((c - w) / d).toFixed(4), +((c + w) / d).toFixed(4)];
}

// Pure rules: reading + context + limits -> list of { flag, level, message }
function evaluateEnv(r, ctx, L) {
  const out = [];
  if (r.temp_c >= L.temp_alarm_c) out.push({ flag: 'over_temp', level: 'alarm', message: `${r.temp_c} °C (alarm at ${L.temp_alarm_c} °C)` });
  else if (r.temp_c >= L.temp_warn_c) out.push({ flag: 'over_temp', level: 'warning', message: `${r.temp_c} °C (warning at ${L.temp_warn_c} °C)` });

  if (r.rh >= L.rh_alarm) out.push({ flag: 'high_rh', level: 'alarm', message: `${r.rh} %RH (alarm at ${L.rh_alarm} %)` });
  else if (r.rh >= L.rh_warn) out.push({ flag: 'high_rh', level: 'warning', message: `${r.rh} %RH (warning at ${L.rh_warn} %)` });

  const spread = +(r.temp_c - r.dew_point_c).toFixed(1);
  if (spread <= 1) out.push({ flag: 'condensation', level: 'alarm', message: `only ${spread} °C above dew point: water likely forming on cold surfaces` });
  else if (spread <= L.dew_margin_c) out.push({ flag: 'condensation', level: 'warning', message: `${spread} °C above dew point (${r.dew_point_c} °C)` });

  if (ctx.minTemp !== null && r.temp_c - ctx.minTemp >= L.rise_c) {
    out.push({ flag: 'rapid_rise', level: 'warning',
      message: `+${(r.temp_c - ctx.minTemp).toFixed(1)} °C within ${L.rise_window_min} min (cooling/ventilation?)` });
  }
  if (r.rh >= L.rh_warn && ctx.edgeOnline && ctx.readingGapSec !== null && ctx.readingGapSec >= CFG.readingGapSec) {
    out.push({ flag: 'display_fog', level: 'warning',
      message: `no meter reading for ${Math.round(ctx.readingGapSec)} s at ${r.rh} %RH: display may be fogged` });
  }
  if (ctx.stuck) out.push({ flag: 'sensor_stuck', level: 'warning', message: `same values for ${CFG.stuckMin} min: check the sensor` });
  return out;
}

const activeList = (meterId) => [...(envActive.get(meterId) || new Map())].map(([flag, f]) => ({
  flag, level: f.level, message: f.message, since: f.since, ...FLAG_INFO[flag] }));

// Raise / update / clear the flags owned by `scope`; returns true if anything changed.
async function applyFlags(meterId, results, scope) {
  if (!envActive.has(meterId)) envActive.set(meterId, new Map());
  const act = envActive.get(meterId);
  let changed = false;
  for (const flag of scope) {
    const now = results.find((x) => x.flag === flag);
    const cur = act.get(flag);
    if (now && !cur) {
      const { rows: [e] } = await pool.query(
        `INSERT INTO env_events (meter_id, flag, level, message) VALUES ($1,$2,$3,$4) RETURNING id, raised_at`,
        [meterId, flag, now.level, now.message]);
      act.set(flag, { level: now.level, message: now.message, since: e.raised_at, eventId: e.id });
      changed = true;
    } else if (now && cur) {
      if (LEVEL_RANK[now.level] > LEVEL_RANK[cur.level]) {           // escalation: keep worst level in the log
        await pool.query('UPDATE env_events SET level = $2, message = $3 WHERE id = $1', [cur.eventId, now.level, now.message]);
        changed = true;
      } else if (now.level !== cur.level) changed = true;
      cur.level = now.level; cur.message = now.message;
    } else if (!now && cur) {
      await pool.query('UPDATE env_events SET cleared_at = now() WHERE id = $1', [cur.eventId]);
      act.delete(flag);
      changed = true;
    }
  }
  if (changed) {
    const flags = activeList(meterId);
    mq.publish(`ntu/iot/lab/${meterId}/env_alarm`, JSON.stringify({ meter_id: meterId, flags, at: new Date().toISOString() }),
      { qos: 1, retain: true });
    io.emit('env_flags', { meter_id: meterId, flags });
    for (const f of flags) console.log(`[env] ${meterId} ${f.level.toUpperCase()} ${f.flag}: ${f.message}`);
    if (!flags.length) console.log(`[env] ${meterId} all environment flags cleared`);
  }
  return changed;
}

async function handleEnv(meterId, msg) {
  const temp = Number(msg.temp_c), rh = Number(msg.rh);
  if (!Number.isFinite(temp) || !Number.isFinite(rh) || temp < -40 || temp > 80 || rh < 0 || rh > 100) {
    console.error(`[env] ${meterId}: ignored implausible values`, msg);
    return;
  }
  const ts = msg.ts ? new Date(msg.ts) : new Date();
  if (await isDuplicate('env_readings', meterId, ts, msg)) {
    return console.log(`[env] ${meterId} duplicate message seq ${msg.seq} ignored`);
  }
  let dew = Number(msg.dew_point_c);
  if (!Number.isFinite(dew)) {                      // Magnus formula, same as the Pi
    dew = +dewPoint(temp, rh).toFixed(1);
  }
  const r = { temp_c: temp, rh, dew_point_c: dew };
  lastEnvAt.set(meterId, new Date());
  const L = await envLimits(meterId);

  const { rows: [w] } = await pool.query(
    `SELECT MIN(temp_c)::float AS min_temp FROM env_readings
      WHERE meter_id = $1 AND ts >= $2::timestamptz - make_interval(mins => $3)`, [meterId, ts, L.rise_window_min]);
  // Stuck: every stored value over the last stuckMin minutes is identical, and so is this one
  const { rows: [st] } = await pool.query(
    `SELECT COUNT(*)::int AS n, MIN(temp_c)::float AS t0, MAX(temp_c)::float AS t1,
            MIN(rh)::float AS h0, MAX(rh)::float AS h1, MIN(ts) AS first
       FROM env_readings WHERE meter_id = $1 AND ts >= $2::timestamptz - make_interval(mins => $3)`,
    [meterId, ts, CFG.stuckMin]);
  const stuck = st.n >= 5 && st.t0 === st.t1 && st.h0 === st.h1 && st.t0 === temp && st.h0 === rh
    && (ts - new Date(st.first)) / 60000 >= CFG.stuckMin * 0.9;
  const lr = lastReadingAt.get(meterId);
  const ctx = {
    minTemp: w.min_temp,
    stuck,
    edgeOnline: edgeStatus.get(meterId) === 'online',
    readingGapSec: lr ? (Date.now() - lr) / 1000 : null,
  };

  const results = evaluateEnv(r, ctx, L);
  await applyFlags(meterId, results, [...READING_FLAGS, 'sensor_offline']);   // data arrived => not offline
  const flags = activeList(meterId);

  const { rows: [row] } = await pool.query(
    `INSERT INTO env_readings (meter_id, ts, temp_c, rh, dew_point_c, flags, seq) VALUES ($1,$2,$3,$4,$5,$6,$7)
     ON CONFLICT (meter_id, ts, seq) WHERE seq IS NOT NULL DO NOTHING
     RETURNING id, meter_id, ts, temp_c::float, rh::float, dew_point_c::float, flags`,
    [meterId, ts, temp, rh, dew, flags.map((f) => f.flag), seqOf(msg)]);
  if (!row) return console.log(`[env] ${meterId} duplicate message seq ${msg.seq} ignored`);
  io.emit('env', { reading: row, flags });
  console.log(`[env] ${meterId} ${temp} °C ${rh} %RH dew ${dew} °C ` +
    (flags.length ? flags.map((f) => `${f.level}:${f.flag}`).join(' ') : 'ok'));
}

// Sensor offline check: runs on a timer because "no message" never triggers handleEnv.
setInterval(async () => {
  for (const [meterId, at] of lastEnvAt) {
    const age = (Date.now() - at) / 1000;
    const res = age >= CFG.envOfflineSec
      ? [{ flag: 'sensor_offline', level: 'warning', message: `no temperature/humidity data for ${Math.round(age)} s` }] : [];
    try { await applyFlags(meterId, res, ['sensor_offline']); } catch (e) { console.error('[env] timer:', e.message); }
  }
}, 15000);

// ---------- ingest ----------
// MQTT QoS 1 can deliver the same message twice: same meter, same timestamp, same seq.
const seqOf = (msg) => (Number.isInteger(msg.seq) ? msg.seq : null);
async function isDuplicate(table, meterId, ts, msg) {
  if (seqOf(msg) === null) return false;
  const { rowCount } = await pool.query(
    `SELECT 1 FROM ${table} WHERE meter_id = $1 AND ts = $2 AND seq = $3`, [meterId, ts, seqOf(msg)]);
  return rowCount > 0;
}

// The environment reading closest in time to a meter reading (at most envJoinSec apart), or null.
async function nearestEnvId(meterId, ts) {
  const { rows: [e] } = await pool.query(
    `SELECT id FROM env_readings
      WHERE meter_id = $1 AND ts BETWEEN $2::timestamptz - make_interval(secs => $3)
                                     AND $2::timestamptz + make_interval(secs => $3)
      ORDER BY abs(extract(epoch FROM ts - $2::timestamptz)) LIMIT 1`, [meterId, ts, CFG.envJoinSec]);
  return e ? e.id : null;
}

async function handleReading(meterId, msg) {
  lastReadingAt.set(meterId, Date.now());
  const ts = msg.ts ? new Date(msg.ts) : new Date();
  if (await isDuplicate('readings', meterId, ts, msg)) {
    return console.log(`[ingest] ${meterId} duplicate message seq ${msg.seq} ignored`);
  }
  const kwh = typeof msg.kwh === 'number' && Number.isFinite(msg.kwh) ? msg.kwh : null;
  const conf = typeof msg.confidence === 'number' ? msg.confidence : null;

  const { rows: [prev] } = await pool.query(
    `SELECT kwh::float, ts FROM readings WHERE meter_id = $1 AND is_valid
      ORDER BY ts DESC LIMIT 1`, [meterId]);

  let reject = null, delta = null, powerW = null;
  if (kwh === null) reject = 'unparseable display text';
  else if (conf !== null && conf < CFG.minConfidence) reject = `low OCR confidence (${conf})`;
  else if (prev) {
    delta = +(kwh - prev.kwh).toFixed(3);
    if (delta < 0) reject = `register rollback (${delta} kWh)`;
    else if (delta > CFG.maxDeltaKwh) reject = `implausible jump (+${delta} kWh)`;
    else {
      // Display resolution is 0.1 kWh, so per-reading power is quantised; average over a window.
      const { rows: [base] } = await pool.query(
        `SELECT kwh::float, ts FROM readings WHERE meter_id = $1 AND is_valid
          ORDER BY ts DESC OFFSET $2 LIMIT 1`, [meterId, CFG.powerWindow - 1]);
      const ref = base || prev;
      const dtSec = (ts - new Date(ref.ts)) / 1000;
      if (dtSec > 0) powerW = +(((kwh - ref.kwh) * 3.6e6) / (dtSec * CFG.timeScale)).toFixed(1);
    }
  }
  if (reject) delta = null;

  const { rows: [row] } = await pool.query(
    `INSERT INTO readings (meter_id, ts, raw_text, kwh, delta_kwh, power_w, confidence, is_valid, reject_reason,
                           seq, env_id)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
     ON CONFLICT (meter_id, ts, seq) WHERE seq IS NOT NULL DO NOTHING
     RETURNING id, meter_id, ts, raw_text, kwh::float, delta_kwh::float, power_w::float,
               confidence, is_valid, reject_reason, env_id`,
    [meterId, ts, msg.raw_text ?? null, kwh ?? 0, delta, powerW, conf, !reject, reject,
     seqOf(msg), await nearestEnvId(meterId, ts)]);
  if (!row) return console.log(`[ingest] ${meterId} duplicate message seq ${msg.seq} ignored`);
  if (row.env_id) {                       // add the linked temperature/humidity for the dashboard table
    const { rows: [e] } = await pool.query(
      'SELECT temp_c::float, rh::float, dew_point_c::float FROM env_readings WHERE id = $1', [row.env_id]);
    if (e) Object.assign(row, { env_temp_c: e.temp_c, env_rh: e.rh, env_dew_point_c: e.dew_point_c });
  }

  const budget = await budgetStatus(meterId);
  io.emit('reading', { reading: row, budget });

  if (budget && lastBudgetState.get(meterId) !== budget.state) {
    if (lastBudgetState.has(meterId) || budget.state !== 'ok') {
      const alarm = { meter_id: meterId, ...budget, at: new Date().toISOString() };
      mq.publish(`ntu/iot/lab/${meterId}/alarm`, JSON.stringify(alarm), { qos: 1, retain: true });
      io.emit('alarm', alarm);
    }
    lastBudgetState.set(meterId, budget.state);
  }
  console.log(`[ingest] ${meterId} ${row.raw_text} kWh d=${delta ?? '-'} ` +
    (reject ? `REJECTED: ${reject}` : `budget ${budget?.pct}% ${budget?.state}`));
}

// Persistent session: with a fixed clientId and clean: false, the broker keeps QoS 1 messages for the
// backend while it is down (laptop asleep, restart) and delivers them when it reconnects.
const mq = mqtt.connect(CFG.mqttUrl, { clientId: 'meter-backend', clean: false });
mq.on('connect', () => {
  console.log(`[mqtt] connected ${CFG.mqttUrl}`);
  mq.subscribe(['ntu/iot/lab/+/reading', 'ntu/iot/lab/+/status', 'ntu/iot/lab/+/env'], { qos: 1 });
});
mq.on('error', (e) => console.error('[mqtt]', e.message));
// Messages are handled one at a time, in arrival order. Each reading is compared with the previous valid one,
// so handling two at once (e.g. a backlog delivered after a restart) would compare both with the same value.
let ingestQueue = Promise.resolve();
mq.on('message', (topic, buf) => {
  ingestQueue = ingestQueue.then(() => handleMessage(topic, buf));
});
async function handleMessage(topic, buf) {
  const [, , , meterId, kind] = topic.split('/');
  if (kind !== 'reading' && kind !== 'status' && kind !== 'env') return;
  if (kind === 'status') {
    edgeStatus.set(meterId, buf.toString());
    return io.emit('edge_status', { meter_id: meterId, status: buf.toString() });
  }
  try {
    const msg = JSON.parse(buf.toString());
    await pool.query(
      `INSERT INTO meters (meter_id, location, display_type) VALUES ($1, 'unregistered', $2)
       ON CONFLICT (meter_id) DO NOTHING`, [meterId, msg.display_type || '7SEG_LCD']);
    if (kind === 'env') await handleEnv(meterId, msg);
    else await handleReading(meterId, msg);
  } catch (e) {
    console.error(`[ingest] ${topic}:`, e.message);
  }
}

// ---------- REST ----------
const wrap = (fn) => (req, res) => fn(req, res).catch((e) => res.status(500).json({ error: e.message }));

app.get('/api/meters', wrap(async (_req, res) => {
  res.json((await pool.query('SELECT * FROM meters ORDER BY meter_id')).rows);
}));

app.get('/api/readings/:meter', wrap(async (req, res) => {
  const limit = Math.min(Number(req.query.limit) || 120, 2000);
  const { rows } = await pool.query(
    `SELECT r.id, r.meter_id, r.ts, r.raw_text, r.kwh::float, r.delta_kwh::float, r.power_w::float,
            r.confidence, r.is_valid, r.reject_reason, r.env_id,
            e.temp_c::float AS env_temp_c, e.rh::float AS env_rh, e.dew_point_c::float AS env_dew_point_c
       FROM readings r LEFT JOIN env_readings e ON e.id = r.env_id
      WHERE r.meter_id = $1 ORDER BY r.ts DESC LIMIT $2`, [req.params.meter, limit]);
  res.json(rows.reverse());
}));

app.get('/api/budget/:meter', wrap(async (req, res) => {
  res.json(await budgetStatus(req.params.meter));
}));

app.put('/api/budget/:meter', wrap(async (req, res) => {
  const limit = Number(req.body.limit_kwh);
  const warn = Number(req.body.warn_pct ?? 80);
  const period = req.body.period === 'monthly' ? 'monthly' : 'daily';
  if (!(limit > 0) || !(warn >= 1 && warn <= 100)) return res.status(400).json({ error: 'invalid budget' });
  await pool.query(
    `INSERT INTO budgets (meter_id, period, limit_kwh, warn_pct) VALUES ($1,$2,$3,$4)
     ON CONFLICT (meter_id) DO UPDATE SET period=$2, limit_kwh=$3, warn_pct=$4, updated_at=now()`,
    [req.params.meter, period, limit, warn]);
  const budget = await budgetStatus(req.params.meter);
  lastBudgetState.set(req.params.meter, budget.state);
  io.emit('budget', { meter_id: req.params.meter, budget });
  res.json(budget);
}));

app.get('/api/env/:meter', wrap(async (req, res) => {
  const limit = Math.min(Number(req.query.limit) || 360, 5000);
  const { rows } = await pool.query(
    `SELECT id, meter_id, ts, temp_c::float, rh::float, dew_point_c::float, flags
       FROM env_readings WHERE meter_id = $1 ORDER BY ts DESC LIMIT $2`, [req.params.meter, limit]);
  res.json({ readings: rows.reverse(), flags: activeList(req.params.meter), limits: await envLimits(req.params.meter) });
}));

app.get('/api/env-events/:meter', wrap(async (req, res) => {
  const { rows } = await pool.query(
    `SELECT id, flag, level, message, raised_at, cleared_at FROM env_events
      WHERE meter_id = $1 ORDER BY raised_at DESC LIMIT $2`, [req.params.meter, Math.min(Number(req.query.limit) || 20, 500)]);
  res.json(rows.map((e) => ({ ...e, ...FLAG_INFO[e.flag] })));
}));

app.put('/api/env-limits/:meter', wrap(async (req, res) => {
  const L = await envLimits(req.params.meter);
  const keys = ['temp_warn_c', 'temp_alarm_c', 'rh_warn', 'rh_alarm', 'dew_margin_c', 'rise_c', 'rise_window_min'];
  for (const k of keys) if (req.body[k] !== undefined) L[k] = Number(req.body[k]);
  const ok = keys.every((k) => Number.isFinite(L[k])) && L.temp_warn_c < L.temp_alarm_c && L.rh_warn < L.rh_alarm
    && L.rh_alarm <= 100 && L.dew_margin_c > 0 && L.rise_c > 0 && L.rise_window_min >= 1;
  if (!ok) return res.status(400).json({ error: 'invalid limits (warning must be below alarm, all positive)' });
  await pool.query(
    `UPDATE env_limits SET temp_warn_c=$2, temp_alarm_c=$3, rh_warn=$4, rh_alarm=$5, dew_margin_c=$6,
            rise_c=$7, rise_window_min=$8, updated_at=now() WHERE meter_id=$1`,
    [req.params.meter, ...keys.map((k) => L[k])]);
  io.emit('env_limits', { meter_id: req.params.meter, limits: L });
  res.json(L);
}));

// OCR rejections vs temperature and dew-point margin (report Section VI-H, Table XVIII).
// Each band: readings, rejected, rate and a Wilson 95% interval. Readings with no linked env data are counted apart.
app.get('/api/analysis/env-rejections/:meter', wrap(async (req, res) => {
  const hours = Math.min(Number(req.query.hours) || 24, 24 * 90);
  const { rows } = await pool.query(
    `SELECT is_valid, temp_c::float AS t, (temp_c - dew_point_c)::float AS margin
       FROM readings_with_env
      WHERE meter_id = $1 AND ts >= now() - make_interval(hours => $2)`, [req.params.meter, hours]);
  const linked = rows.filter((r) => r.t !== null);
  const bands = (key, edges, label) => {
    const out = [];
    for (let i = 0; i < edges.length - 1; i++) {
      const inBand = linked.filter((r) => r[key] !== null && r[key] >= edges[i] && r[key] < edges[i + 1]);
      if (!inBand.length) continue;
      const rej = inBand.filter((r) => !r.is_valid).length;
      out.push({ band: label(edges[i], edges[i + 1]), n: inBand.length, rejected: rej,
        rate: +(rej / inBand.length).toFixed(4), ci95: wilson(rej, inBand.length) });
    }
    return out;
  };
  const tEdges = []; for (let t = -40; t <= 80; t += 2) tEdges.push(t);
  res.json({
    meter_id: req.params.meter, hours,
    readings: rows.length, linked: linked.length, unlinked: rows.length - linked.length,
    by_temperature: bands('t', tEdges, (a, b) => `${a} to ${b} °C`),
    by_dew_point_margin: bands('margin', [-Infinity, 3, 6, 9, Infinity],
      (a, b) => (a === -Infinity ? `under ${b} °C` : b === Infinity ? `${a} °C or more` : `${a} to ${b} °C`)),
  });
}));

app.get('/api/health', wrap(async (_req, res) => {
  await pool.query('SELECT 1');
  res.json({ ok: true, mqtt: mq.connected });
}));

ensureEnvSchema()
  .catch((e) => console.error('[env] could not create tables (run db/schema.sql):', e.message))
  .finally(() => server.listen(CFG.port, () => console.log(`[http] dashboard on http://localhost:${CFG.port}`)));
