// env.js - pure environment logic (no database, no MQTT, no timers) so it can be unit-tested.
// server.js does the I/O and calls these functions.
'use strict';

// ---------- configuration (environment variables, with defaults) ----------
function loadConfig(e = process.env) {
  const n = (k, d) => (e[k] !== undefined && e[k] !== '' ? Number(e[k]) : d);
  return {
    maxStepC: n('ENV_MAX_STEP_C', 5),          // larger step from the previous valid reading = suspicious
    maxStepRh: n('ENV_MAX_STEP_RH', 15),
    stepWindowS: n('ENV_STEP_WINDOW_S', 90),   // ... only compared with a previous reading this recent
    hystC: n('ENV_HYST_C', 0.5),               // a flag clears / steps down only this far past its limit
    hystRh: n('ENV_HYST_RH', 2),
    offlineS: n('ENV_OFFLINE_SEC', 60),        // no valid env reading this long => "No data" + sensor_offline
    joinS: n('ENV_JOIN_SEC', 30),              // meter reading <-> env reading at most this far apart
    readingGapS: n('READING_GAP_SEC', 60),     // no meter reading this long (+ humid) => display_fog
    stuckMin: n('ENV_STUCK_MIN', 30),          // identical values this long => sensor_stuck
  };
}

// ---------- flags shown on the dashboard ----------
const FLAG_INFO = {
  over_temp:      { icon: '🌡️', title: 'High temperature' },
  high_rh:        { icon: '💧', title: 'High humidity' },
  condensation:   { icon: '❄️', title: 'Condensation risk' },
  rapid_rise:     { icon: '📈', title: 'Rapid temperature rise' },
  display_fog:    { icon: '🌫️', title: 'Meter unreadable in humid air' },
  sensor_stuck:   { icon: '🔁', title: 'Sensor value stuck' },
  sensor_offline: { icon: '🔌', title: 'Sensor offline' },
};
const READING_FLAGS = ['over_temp', 'high_rh', 'condensation', 'rapid_rise', 'display_fog', 'sensor_stuck'];
const CONDENSATION_ALARM_C = 1;   // margin (temperature - dew point) at or below this = condensation alarm

// ---------- dew point: Magnus formula, Alduchov & Eskridge (1996) coefficients, same as edge/env_sensor.py ----------
const MAGNUS_A = 17.625, MAGNUS_B = 243.04;
function dewPoint(tempC, rh) {
  if (!Number.isFinite(tempC) || !Number.isFinite(rh) || rh <= 0) return null;   // ln(0) is undefined
  const g = Math.log(rh / 100) + (MAGNUS_A * tempC) / (MAGNUS_B + tempC);
  return +((MAGNUS_B * g) / (MAGNUS_A - g)).toFixed(1);
}

// ---------- validation ----------
// prev = last VALID reading of this meter {temp_c, rh, ts}; pending = last reading rejected as an
// implausible step {temp_c, rh, ts} (or null). Returns {ok, reason, temp_c, rh, confirmed}.
// A big step is rejected ONCE. If the next reading agrees with that rejected one (within the step
// limits) the jump is real: it is accepted ("confirmed") and the rapid-rise rule sees it. A one-sample
// spike is never confirmed, because the reading after it is back near the old value.
function num(v) {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean') return NaN;
  return typeof v === 'number' ? v : Number(v);
}
function validateEnv(msg, prev, pending, cfg, ts) {
  const temp = num(msg.temp_c);
  const rh = num(msg.rh !== undefined ? msg.rh : msg.rh_pct);   // the Pi sends "rh"; "rh_pct" accepted too
  const out = { temp_c: Number.isFinite(temp) ? temp : null, rh: Number.isFinite(rh) ? rh : null };
  if (!Number.isFinite(temp) || !Number.isFinite(rh)) return { ...out, ok: false, reason: 'unparseable' };
  if (temp < -40 || temp > 80 || rh < 0 || rh > 100) return { ...out, ok: false, reason: 'out of range' };
  const near = (a) => Math.abs(temp - a.temp_c) <= cfg.maxStepC && Math.abs(rh - a.rh) <= cfg.maxStepRh;
  if (prev && (ts - new Date(prev.ts)) / 1000 <= cfg.stepWindowS && !near(prev)) {
    if (pending && (ts - new Date(pending.ts)) / 1000 <= cfg.stepWindowS && near(pending)) {
      return { ...out, ok: true, reason: null, confirmed: true };
    }
    const dt = +(temp - prev.temp_c).toFixed(1), dh = +(rh - prev.rh).toFixed(1);
    return { ...out, ok: false, reason: `implausible step (${dt >= 0 ? '+' : ''}${dt} °C, ${dh >= 0 ? '+' : ''}${dh} %RH)` };
  }
  return { ...out, ok: true, reason: null };
}

// ---------- flag rules ----------
// r = {temp_c, rh, dew_point_c}; L = thresholds (env_limits row); cur = Map(flag -> {level}) of active flags
// 75 -> "75 s", 600 -> "10 min", 9000 -> "2.5 h", 200000 -> "2.3 days"
function fmtDuration(sec) {
  if (sec < 120) return `${Math.round(sec)} s`;
  if (sec < 7200) return `${Math.round(sec / 60)} min`;
  if (sec < 172800) return `${(sec / 3600).toFixed(1)} h`;
  return `${(sec / 86400).toFixed(1)} days`;
}

// ctx = {minTemp, edgeOnline, readingGapSec, stuck}. Returns [{flag, level, message}].
// Hysteresis: a flag RAISES at its limit, but only CLEARS (or steps down from alarm to warning) once the
// value is past the limit by hystC / hystRh. That stops on/off flicker when a value sits on a limit.
function levelFor(value, warn, alarm, hyst, curLevel, higherIsWorse = true) {
  const past = (v, lim, h) => (higherIsWorse ? v >= lim - h : v <= lim + h);
  if (past(value, alarm, 0) || (curLevel === 'alarm' && past(value, alarm, hyst))) return 'alarm';
  if (past(value, warn, 0) || (curLevel && past(value, warn, hyst))) return 'warning';
  return null;
}
function evaluateFlags(r, ctx, L, cur, cfg) {
  const lv = (f) => cur.get(f)?.level || null;
  const out = [];
  const t = levelFor(r.temp_c, L.temp_warn_c, L.temp_alarm_c, cfg.hystC, lv('over_temp'));
  if (t) out.push({ flag: 'over_temp', level: t,
    message: `${r.temp_c} °C (${t} at ${t === 'alarm' ? L.temp_alarm_c : L.temp_warn_c} °C)` });

  const h = levelFor(r.rh, L.rh_warn, L.rh_alarm, cfg.hystRh, lv('high_rh'));
  if (h) out.push({ flag: 'high_rh', level: h,
    message: `${r.rh} %RH (${h} at ${h === 'alarm' ? L.rh_alarm : L.rh_warn} %)` });

  if (r.dew_point_c !== null && r.dew_point_c !== undefined) {
    const margin = +(r.temp_c - r.dew_point_c).toFixed(1);
    const c = levelFor(margin, L.dew_margin_c, CONDENSATION_ALARM_C, cfg.hystC, lv('condensation'), false);
    if (c === 'alarm') out.push({ flag: 'condensation', level: c,
      message: `only ${margin} °C above dew point: water likely forming on cold surfaces` });
    else if (c) out.push({ flag: 'condensation', level: c, message: `${margin} °C above dew point (${r.dew_point_c} °C)` });
  }

  if (ctx.minTemp !== null && ctx.minTemp !== undefined) {
    const rise = +(r.temp_c - ctx.minTemp).toFixed(1);
    if (rise >= L.rise_c || (lv('rapid_rise') && rise >= L.rise_c - cfg.hystC)) {
      out.push({ flag: 'rapid_rise', level: 'warning',
        message: `+${rise} °C within ${L.rise_window_min} min (cooling/ventilation?)` });
    }
  }

  const humid = r.rh >= L.rh_warn || (lv('display_fog') && r.rh >= L.rh_warn - cfg.hystRh);
  if (humid && ctx.edgeOnline && ctx.readingGapSec !== null && ctx.readingGapSec >= cfg.readingGapS) {
    out.push({ flag: 'display_fog', level: 'warning',
      message: `no meter reading for ${fmtDuration(ctx.readingGapSec)} at ${r.rh} %RH: display may be fogged` });
  }
  if (ctx.stuck) out.push({ flag: 'sensor_stuck', level: 'warning', message: `same values for ${cfg.stuckMin} min: check the sensor` });
  return out;
}

// ---------- event state machine ----------
// One OPEN event per flag at a time, at the flag's CURRENT level.
//   not active -> active            : open an event
//   level changes (either way)      : close the old event, open a new one at the new level
//   still active at the same level  : keep the event; only the live message changes
//   no longer active                : close the event
// cur = Map(flag -> {level, message, eventId}); desired = [{flag, level, message}]; scope = flags this
// evaluation owns. Returns a list of actions for server.js to apply to the database.
function diffEvents(cur, desired, scope) {
  const actions = [];
  for (const flag of scope) {
    const want = desired.find((d) => d.flag === flag);
    const have = cur.get(flag);
    if (want && !have) actions.push({ type: 'open', flag, level: want.level, message: want.message });
    else if (want && have && want.level !== have.level) {
      actions.push({ type: 'close', flag, eventId: have.eventId });
      actions.push({ type: 'open', flag, level: want.level, message: want.message });
    } else if (want && have) actions.push({ type: 'keep', flag, message: want.message });
    else if (!want && have) actions.push({ type: 'close', flag, eventId: have.eventId });
  }
  return actions;
}

// ---------- statistics for the report ----------
// Wilson score interval for a proportion k/n (95 % with z = 1.96). Returns [low, high].
function wilson(k, n, z = 1.96) {
  if (!n) return [null, null];
  const p = k / n, z2 = z * z;
  const centre = (p + z2 / (2 * n)) / (1 + z2 / n);
  const half = (z * Math.sqrt((p * (1 - p)) / n + z2 / (4 * n * n))) / (1 + z2 / n);
  return [+Math.max(0, centre - half).toFixed(4), +Math.min(1, centre + half).toFixed(4)];
}

module.exports = {
  fmtDuration,
  loadConfig, FLAG_INFO, READING_FLAGS, CONDENSATION_ALARM_C, MAGNUS_A, MAGNUS_B,
  dewPoint, validateEnv, evaluateFlags, levelFor, diffEvents, wilson,
};
