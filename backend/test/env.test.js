// Unit tests for env.js:  cd backend && node --test
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const env = require('../env');

const cfg = env.loadConfig({});
const L = { temp_warn_c: 35, temp_alarm_c: 40, rh_warn: 70, rh_alarm: 80, dew_margin_c: 3, rise_c: 3, rise_window_min: 10 };
const ctx0 = { minTemp: null, edgeOnline: true, readingGapSec: 5, stuck: false };
const flagsOf = (out) => Object.fromEntries(out.map((f) => [f.flag, f.level]));
const T0 = new Date('2026-12-04T10:00:00Z');
const at = (s) => new Date(T0.getTime() + s * 1000);

test('1. dew point (Magnus 17.625 / 243.04) and condensation margin', () => {
  const cases = [[25, 60, 16.7, 8.3], [30, 70, 23.9, 6.1], [28, 80, 24.2, 3.8], [26, 90, 24.2, 1.8]];
  for (const [t, h, dew, margin] of cases) {
    const d = env.dewPoint(t, h);
    assert.ok(Math.abs(d - dew) <= 0.05, `${t} °C ${h} % -> ${d}, expected ${dew}`);
    assert.ok(Math.abs(t - d - margin) <= 0.05, `margin ${t - d}, expected ${margin}`);
    const flags = flagsOf(env.evaluateFlags({ temp_c: t, rh: h, dew_point_c: d }, ctx0,
      { ...L, rh_warn: 99, rh_alarm: 100 }, new Map(), cfg));
    assert.equal('condensation' in flags, margin <= 3, `${t} °C ${h} %: condensation only below a 3 °C margin`);
  }
});

test('2. RH = 0 gives a NULL dew point, no crash, no condensation flag', () => {
  assert.equal(env.dewPoint(25, 0), null);
  assert.equal(env.dewPoint(25, NaN), null);
  const out = env.evaluateFlags({ temp_c: 25, rh: 0, dew_point_c: null }, ctx0, L, new Map(), cfg);
  assert.deepEqual(out, []);
});

test('3. validation rules and their reasons', () => {
  const v = (m, prev = null, pending = null, ts = at(0)) => env.validateEnv(m, prev, pending, cfg, ts);
  assert.equal(v({ rh: 50 }).reason, 'unparseable');
  assert.equal(v({ temp_c: null, rh: 50 }).reason, 'unparseable');
  assert.equal(v({ temp_c: 'abc', rh: 50 }).reason, 'unparseable');
  assert.equal(v({ temp_c: 25 }).reason, 'unparseable');
  assert.equal(v({ temp_c: 81, rh: 50 }).reason, 'out of range');
  assert.equal(v({ temp_c: -41, rh: 50 }).reason, 'out of range');
  assert.equal(v({ temp_c: 25, rh: 101 }).reason, 'out of range');
  assert.equal(v({ temp_c: 25, rh: -1 }).reason, 'out of range');
  assert.equal(v({ temp_c: 25, rh_pct: 50 }).ok, true, 'rh_pct is accepted as an alias of rh');
  const prev = { temp_c: 25, rh: 50, ts: at(0) };
  assert.match(v({ temp_c: 31, rh: 50 }, prev, null, at(10)).reason, /^implausible step \(\+6 °C/);
  assert.match(v({ temp_c: 25, rh: 66 }, prev, null, at(10)).reason, /^implausible step .*\+16 %RH\)/);
  assert.equal(v({ temp_c: 29.9, rh: 64.9 }, prev, null, at(10)).ok, true, 'just inside both step limits');
  assert.equal(v({ temp_c: 31, rh: 50 }, prev, null, at(91)).ok, true, 'previous reading too old to compare');
});

test('4. rapid rise: a confirmed real rise flags, a one-sample spike is rejected', () => {
  // spike: 25 -> 40 -> 25.1
  let prev = { temp_c: 25, rh: 50, ts: at(0) };
  const s1 = env.validateEnv({ temp_c: 40, rh: 50 }, prev, null, cfg, at(10));
  assert.equal(s1.ok, false);
  const pending = { temp_c: 40, rh: 50, ts: at(10) };
  const s2 = env.validateEnv({ temp_c: 25.1, rh: 50 }, prev, pending, cfg, at(20));
  assert.equal(s2.ok, true);
  assert.ok(!s2.confirmed, 'the reading after a spike is a normal reading, not a confirmation');
  // min over the window only includes VALID readings (25, 25.1), so no rapid rise
  let out = env.evaluateFlags({ temp_c: 25.1, rh: 50, dew_point_c: env.dewPoint(25.1, 50) },
    { ...ctx0, minTemp: 25 }, L, new Map(), cfg);
  assert.ok(!('rapid_rise' in flagsOf(out)));

  // real jump: 25 -> 32 (rejected once) -> 32.2 (confirms) -> rapid rise
  const r1 = env.validateEnv({ temp_c: 32, rh: 50 }, prev, null, cfg, at(10));
  assert.equal(r1.ok, false);
  const r2 = env.validateEnv({ temp_c: 32.2, rh: 50 }, prev, { temp_c: 32, rh: 50, ts: at(10) }, cfg, at(20));
  assert.equal(r2.ok, true);
  assert.equal(r2.confirmed, true);
  out = env.evaluateFlags({ temp_c: 32.2, rh: 50, dew_point_c: env.dewPoint(32.2, 50) },
    { ...ctx0, minTemp: 25 }, L, new Map(), cfg);
  assert.equal(flagsOf(out).rapid_rise, 'warning');

  // gradual real rise in small steps (never rejected) also flags
  prev = { temp_c: 25, rh: 50, ts: at(0) };
  for (let i = 1; i <= 4; i++) {
    const v = env.validateEnv({ temp_c: 25 + i, rh: 50 }, prev, null, cfg, at(i * 30));
    assert.equal(v.ok, true);
    prev = { temp_c: 25 + i, rh: 50, ts: at(i * 30) };
  }
  out = env.evaluateFlags({ temp_c: 29, rh: 50, dew_point_c: env.dewPoint(29, 50) }, { ...ctx0, minTemp: 25 }, L, new Map(), cfg);
  assert.equal(flagsOf(out).rapid_rise, 'warning');
});

test('5. event state machine: open, escalate, step down, close, hysteresis', () => {
  const cur = new Map();
  const apply = (desired) => {
    const acts = env.diffEvents(cur, desired, env.READING_FLAGS);
    let id = 100 + Math.floor(Math.random() * 1000);
    for (const a of acts) {
      if (a.type === 'open') cur.set(a.flag, { level: a.level, message: a.message, eventId: id++ });
      if (a.type === 'close') cur.delete(a.flag);
    }
    return acts.filter((a) => a.type !== 'keep').map((a) => `${a.type}:${a.flag}${a.level ? ':' + a.level : ''}`);
  };
  const temp = (t) => env.evaluateFlags({ temp_c: t, rh: 50, dew_point_c: env.dewPoint(t, 50) }, ctx0,
    { ...L, dew_margin_c: 0.1 }, cur, cfg).filter((f) => f.flag === 'over_temp');

  assert.deepEqual(apply(temp(30)), []);
  assert.deepEqual(apply(temp(35.5)), ['open:over_temp:warning'], 'warning opens');
  assert.deepEqual(apply(temp(41)), ['close:over_temp', 'open:over_temp:alarm'], 'alarm: warning event closed, alarm opened');
  assert.deepEqual(apply(temp(39.8)), [], 'hysteresis: 39.8 is within 0.5 °C of the alarm level, alarm stays');
  assert.deepEqual(apply(temp(39.4)), ['close:over_temp', 'open:over_temp:warning'], 'drop to warning closes the alarm (G5)');
  assert.deepEqual(apply(temp(34.7)), [], 'hysteresis: 34.7 is within 0.5 °C of the warning level, warning stays');
  assert.deepEqual(apply(temp(34.4)), ['close:over_temp'], 'below warning - hysteresis closes everything');

  // flicker test: a value bouncing on the warning limit opens only one event
  const bounces = [35.0, 34.8, 35.1, 34.9, 35.0, 34.6].map((t) => apply(temp(t))).flat();
  assert.deepEqual(bounces, ['open:over_temp:warning']);

  // humidity: alarm -> warning with the user's case (88.6 % with alarm at 90 %)
  cur.clear();
  const hum = (h, lim) => env.evaluateFlags({ temp_c: 30, rh: h, dew_point_c: null }, ctx0, lim, cur, cfg)
    .filter((f) => f.flag === 'high_rh');
  const L2 = { ...L, rh_warn: 85, rh_alarm: 90 };
  apply(hum(91, L2));
  assert.equal(cur.get('high_rh').level, 'alarm');
  assert.deepEqual(apply(hum(87.9, L2)), ['close:high_rh', 'open:high_rh:warning'], '88 % -2 hysteresis: back to warning');
  // threshold change takes effect on the next evaluation
  assert.deepEqual(apply(hum(87.9, { ...L, rh_warn: 95, rh_alarm: 98 })), ['close:high_rh']);
});

test('6. Wilson 95 % interval: 5 of 50 is about 0.043 - 0.214', () => {
  const [lo, hi] = env.wilson(5, 50);
  assert.ok(Math.abs(lo - 0.043) < 0.001 && Math.abs(hi - 0.214) < 0.001, `${lo} ${hi}`);
  assert.deepEqual(env.wilson(0, 0), [null, null]);
  assert.equal(env.wilson(0, 10)[0], 0);
});


test('durations in flag messages are readable', () => {
  const { fmtDuration } = require('../env.js');
  assert.equal(fmtDuration(75), '75 s');
  assert.equal(fmtDuration(600), '10 min');
  assert.equal(fmtDuration(9000), '2.5 h');
  assert.equal(fmtDuration(1627775), '18.8 days');
});
