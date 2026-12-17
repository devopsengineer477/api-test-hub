'use strict';
/*
 * Bruno script sandbox runner (child process).
 *
 * Reads one JSON payload from stdin, runs ONE script phase (pre-request,
 * post-response, or tests) inside a fresh vm context, and writes the result
 * after a marker line on stdout.
 *
 * This file is only a scripting surface. The security boundary is enforced by
 * the parent (src/ath/bruno/js_sandbox.py): empty environment, no network
 * namespace, Node's permission model (no fs/child/worker), and
 * --disallow-code-generation-from-strings. Do not add host capabilities here.
 *
 * Supported Bruno API subset: bru.{set,get,delete,has}{Var,EnvVar}, bru.interpolate,
 * bru.sleep (capped), req.{get,set}{Url,Method,Header(s),Body}, res.{status,body,
 * headers,responseTime,getStatus,getBody,getHeader,getHeaders,getResponseTime},
 * test(name, fn), expect(...) (chai-like subset), console.log. Async code and
 * network/sub-request APIs are not supported and are reported.
 */
const vm = require('vm');

const MARK = '\n__ATH_JS_RESULT__';
const MAX_LOGS = 200;
const MAX_LOG_CHARS = 2000;

function errText(e) {
  const m = e && typeof e === 'object' && 'message' in e ? e.message : String(e);
  return String(m).slice(0, 500);
}

function errLine(e, phase) {
  const stack = e && e.stack ? String(e.stack) : '';
  const re = new RegExp(phase + '\\.js:(\\d+)');
  const m = stack.match(re);
  return m ? Number(m[1]) : null;
}

// JSON-safe copy of a checked value, so the report can show "Actual" for passing tests too.
function reportValue(v) {
  if (v === undefined) return null;
  if (v === null || typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') return v;
  try { return JSON.parse(JSON.stringify(v)); } catch (e) { return String(v); }
}

function show(v) {
  try {
    const s = typeof v === 'string' ? JSON.stringify(v) : JSON.stringify(v);
    return s === undefined ? String(v) : s.slice(0, 200);
  } catch (e) {
    return String(v);
  }
}

function sortKeys(v) {
  if (Array.isArray(v)) return v.map(sortKeys);
  if (v && typeof v === 'object') {
    const o = {};
    for (const k of Object.keys(v).sort()) o[k] = sortKeys(v[k]);
    return o;
  }
  return v;
}

function deepEq(a, b) {
  return JSON.stringify(sortKeys(a === undefined ? null : a)) === JSON.stringify(sortKeys(b === undefined ? null : b));
}

class AssertionError extends Error {}

function run(payload) {
  const phase = String(payload.phase || 'pre');
  const ctx = payload.ctx || {};
  const timeoutMs = Math.min(Math.max(Number(payload.timeout_ms) || 2000, 50), 5000);

  const state = {
    vars: Object.assign({}, ctx.vars || {}),
    varsSet: {},
    varsDeleted: [],
    envSet: {},
    envDeleted: [],
    logs: [],
    tests: [],
    lastChecked: undefined,
    hasChecked: false,
    unsupported: [],
  };

  const pushLog = (args) => {
    if (state.logs.length >= MAX_LOGS) return;
    const text = args.map((a) => (typeof a === 'string' ? a : show(a))).join(' ').slice(0, MAX_LOG_CHARS);
    state.logs.push(text);
  };

  // Recorded only when a script actually calls the API.
  const unsupported = (name) => () => {
    if (!state.unsupported.includes(name)) state.unsupported.push(name);
    throw new Error('not supported in the JS sandbox: ' + name);
  };

  const checkKey = (k) => {
    if (typeof k !== 'string' || k.length === 0 || k.length > 200) {
      throw new Error('variable name must be a non-empty string (max 200 chars)');
    }
  };

  // ---- bru ----
  const bru = {
    setVar(k, v) { checkKey(k); state.vars[k] = v; state.varsSet[k] = v; state.varsDeleted = state.varsDeleted.filter((x) => x !== k); },
    getVar(k) { return state.vars[k]; },
    hasVar(k) { return Object.prototype.hasOwnProperty.call(state.vars, k); },
    deleteVar(k) { delete state.vars[k]; state.varsDeleted.push(k); delete state.varsSet[k]; },
    setEnvVar(k, v) { checkKey(k); state.vars[k] = v; state.envSet[k] = v; state.envDeleted = state.envDeleted.filter((x) => x !== k); },
    getEnvVar(k) { return state.vars[k]; },
    hasEnvVar(k) { return Object.prototype.hasOwnProperty.call(state.vars, k); },
    deleteEnvVar(k) { delete state.vars[k]; state.envDeleted.push(k); delete state.envSet[k]; },
    getCollectionVar(k) { return state.vars[k]; },
    getFolderVar(k) { return state.vars[k]; },
    getRequestVar(k) { return state.vars[k]; },
    interpolate(s) {
      return String(s).replace(/\{\{\s*([^}]+?)\s*\}\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(state.vars, k) ? String(state.vars[k]) : m));
    },
    sleep(ms) {
      const n = Math.min(Math.max(0, Number(ms) || 0), 2000);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, n);
    },
    sendRequest: unsupported('bru.sendRequest'),
    runRequest: unsupported('bru.runRequest'),
    setNextRequest: unsupported('bru.setNextRequest'),
    runner: { skipRequest: unsupported('bru.runner.skipRequest'), stopExecution: unsupported('bru.runner.stopExecution') },
  };

  // ---- req ----
  const findHeader = (headers, name) => {
    const want = String(name).toLowerCase();
    for (const k of Object.keys(headers)) if (k.toLowerCase() === want) return k;
    return null;
  };
  const reqInit = ctx.req || {};
  const req = {
    url: reqInit.url,
    method: reqInit.method,
    headers: Object.assign({}, reqInit.headers || {}),
    body: reqInit.body,
    getUrl() { return this.url; },
    setUrl(u) { this.url = String(u); },
    getMethod() { return this.method; },
    setMethod(m) { this.method = String(m).toUpperCase(); },
    getHeader(n) { const k = findHeader(this.headers, n); return k === null ? undefined : this.headers[k]; },
    getHeaders() { return this.headers; },
    setHeader(n, v) { const k = findHeader(this.headers, n); if (k !== null) delete this.headers[k]; this.headers[String(n)] = String(v); },
    setHeaders(o) { for (const k of Object.keys(o || {})) this.setHeader(k, o[k]); },
    deleteHeader(n) { const k = findHeader(this.headers, n); if (k !== null) delete this.headers[k]; },
    getBody() { return this.body; },
    setBody(b) { this.body = b; },
    getName() { return reqInit.name; },
    setTimeout() {},
  };

  // ---- res (post-response / tests only) ----
  let res = undefined;
  if (ctx.res) {
    const r = ctx.res;
    res = {
      status: r.status,
      statusText: r.statusText || '',
      headers: r.headers || {},
      body: r.body,
      responseTime: r.responseTime,
      getStatus() { return this.status; },
      getStatusText() { return this.statusText; },
      getHeader(n) {
        const want = String(n).toLowerCase();
        for (const k of Object.keys(this.headers)) if (k.toLowerCase() === want) return this.headers[k];
        return undefined;
      },
      getHeaders() { return this.headers; },
      getBody() { return this.body; },
      getResponseTime() { return this.responseTime; },
    };
  }

  // ---- tests / expect ----
  const test = (name, fn) => {
    const label = String(name);
    state.hasChecked = false;
    state.lastChecked = undefined;
    const withActual = (entry) => {
      if (state.hasChecked) entry.actual = reportValue(state.lastChecked);
      return entry;
    };
    try {
      const r = fn();
      if (r && typeof r.then === 'function') {
        state.tests.push({ name: label, passed: false, error: 'async tests are not supported in the JS sandbox' });
        return;
      }
      state.tests.push(withActual({ name: label, passed: true, error: null }));
    } catch (e) {
      state.tests.push(withActual({ name: label, passed: false, error: errText(e) }));
    }
  };

  const makeExpect = (actual, neg) => {
    const check = (cond, msg) => {
      const ok = neg ? !cond : cond;
      if (!ok) throw new AssertionError((neg ? 'expected not to ' : 'expected ') + msg + ' (actual: ' + show(actual) + ')');
    };
    const api = {};
    for (const w of ['to', 'be', 'been', 'is', 'that', 'which', 'and', 'has', 'have', 'with', 'at', 'of', 'same', 'deep', 'own', 'any', 'all', 'nested']) {
      Object.defineProperty(api, w, { get() { return api; } });
    }
    Object.defineProperty(api, 'not', { get() { return makeExpect(actual, !neg); } });

    const flags = {
      ok: () => !!actual,
      true: () => actual === true,
      false: () => actual === false,
      null: () => actual === null,
      undefined: () => actual === undefined,
      empty: () => {
        if (typeof actual === 'string' || Array.isArray(actual)) return actual.length === 0;
        if (actual && typeof actual === 'object') return Object.keys(actual).length === 0;
        return false;
      },
    };
    for (const [k, f] of Object.entries(flags)) {
      Object.defineProperty(api, k, { get() { check(f(), 'to be ' + k); return api; } });
    }

    const methods = {
      equal(e) { check(actual === e, 'to equal ' + show(e)); return api; },
      equals(e) { return methods.equal(e); },
      eq(e) { return methods.equal(e); },
      eql(e) { check(deepEq(actual, e), 'to deeply equal ' + show(e)); return api; },
      include(x) {
        let ok;
        if (typeof actual === 'string') ok = actual.includes(String(x));
        else if (Array.isArray(actual)) ok = actual.some((a) => deepEq(a, x)) || actual.includes(x);
        else if (actual && typeof actual === 'object' && x && typeof x === 'object') ok = Object.keys(x).every((k) => deepEq(actual[k], x[k]));
        else if (actual && typeof actual === 'object') ok = Object.prototype.hasOwnProperty.call(actual, x);
        else ok = false;
        check(ok, 'to include ' + show(x));
        return api;
      },
      includes(x) { return methods.include(x); },
      contain(x) { return methods.include(x); },
      contains(x) { return methods.include(x); },
      property(k, v) {
        const has = actual !== null && actual !== undefined && Object.prototype.hasOwnProperty.call(Object(actual), k);
        const cond = arguments.length < 2 ? has : (has && deepEq(actual[k], v));
        check(cond, 'to have property ' + show(k) + (arguments.length > 1 ? ' equal to ' + show(v) : ''));
        return api;
      },
      above(n) { check(actual > n, 'to be above ' + show(n)); return api; },
      gt(n) { return methods.above(n); },
      greaterThan(n) { return methods.above(n); },
      least(n) { check(actual >= n, 'to be at least ' + show(n)); return api; },
      gte(n) { return methods.least(n); },
      below(n) { check(actual < n, 'to be below ' + show(n)); return api; },
      lt(n) { return methods.below(n); },
      lessThan(n) { return methods.below(n); },
      most(n) { check(actual <= n, 'to be at most ' + show(n)); return api; },
      lte(n) { return methods.most(n); },
      length(n) { check(actual !== null && actual !== undefined && actual.length === n, 'to have length ' + show(n)); return api; },
      lengthOf(n) { return methods.length(n); },
      match(re) { check(re instanceof RegExp && re.test(String(actual)), 'to match ' + String(re)); return api; },
      oneOf(list) { check(Array.isArray(list) && list.some((x) => deepEq(x, actual)), 'to be one of ' + show(list)); return api; },
      a(t) { return methods._type(t); },
      an(t) { return methods._type(t); },
      _type(t) {
        let ok;
        if (typeof t === 'function') ok = actual instanceof t;
        else if (t === 'array') ok = Array.isArray(actual);
        else if (t === 'null') ok = actual === null;
        else ok = typeof actual === String(t).toLowerCase();
        check(ok, 'to be a ' + String(t));
        return api;
      },
    };
    for (const [k, f] of Object.entries(methods)) {
      if (k.startsWith('_')) continue;
      Object.defineProperty(api, k, { value: f, enumerable: false, writable: false });
    }
    return api;
  };
  const expect = (actual) => { state.lastChecked = actual; state.hasChecked = true; return makeExpect(actual, false); };

  // ---- console ----
  const consoleObj = {
    log: (...a) => pushLog(a),
    info: (...a) => pushLog(a),
    warn: (...a) => pushLog(a),
    error: (...a) => pushLog(a),
    debug: (...a) => pushLog(a),
  };

  const sandbox = { bru, req, test, expect, console: consoleObj };
  if (res !== undefined) sandbox.res = res;

  const out = {
    ok: true,
    error: null,
    error_line: null,
    vars: { set: state.varsSet, deleted: state.varsDeleted },
    env: { set: state.envSet, deleted: state.envDeleted },
    req: { url: req.url, method: req.method, headers: req.headers, body: req.body },
    tests: state.tests,
    logs: state.logs,
    unsupported: state.unsupported,
  };

  try {
    const vmctx = vm.createContext(sandbox);
    vm.runInContext(String(payload.code || ''), vmctx, { timeout: timeoutMs, filename: phase + '.js' });
  } catch (e) {
    out.ok = false;
    out.error = errText(e);
    out.error_line = errLine(e, phase);
  }

  // refresh mutable state after execution (collections may have grown)
  out.vars = { set: state.varsSet, deleted: state.varsDeleted };
  out.env = { set: state.envSet, deleted: state.envDeleted };
  out.req = { url: req.url, method: req.method, headers: req.headers, body: req.body };
  out.tests = state.tests;
  out.logs = state.logs;
  out.unsupported = state.unsupported;
  return out;
}

function main() {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => { data += d; });
  process.stdin.on('end', () => {
    let payload;
    try {
      payload = JSON.parse(data || '{}');
    } catch (e) {
      process.stdout.write(MARK + JSON.stringify({ ok: false, error: 'invalid payload: ' + errText(e) }));
      return;
    }
    if (payload.phase === 'selftest') {
      selfTest(payload, (res) => process.stdout.write(MARK + JSON.stringify(res)));
      return;
    }
    let result;
    try {
      result = run(payload);
    } catch (e) {
      result = { ok: false, error: 'sandbox error: ' + errText(e) };
    }
    process.stdout.write(MARK + JSON.stringify(result));
  });
}

function selfTest(payload, done) {
  const checks = {};
  const probe = (name, fn) => {
    try { fn(); checks[name] = 'ALLOWED'; } catch (e) { checks[name] = 'denied:' + (e && e.code ? e.code : 'error'); }
  };
  probe('fs_read', () => require('fs').readFileSync('/etc/hostname'));
  probe('child_process', () => require('child_process').execSync('true'));
  checks.vm = vm.runInContext('1+2', vm.createContext({})) === 3 ? 'ok' : 'broken';
  checks.codegen_from_strings = (() => {
    try { vm.runInContext("(function(){ return this.constructor.constructor('return 1')() })()", vm.createContext({})); return 'ALLOWED'; }
    catch (e) { return 'denied'; }
  })();
  // Interfaces: only loopback may exist (true for `--network none` / a network namespace).
  try {
    const exposed = Object.entries(require('os').networkInterfaces())
      .filter(([, addrs]) => (addrs || []).some((a) => !a.internal))
      .map(([name]) => name);
    checks.interfaces = exposed.length === 0 ? 'loopback-only' : 'exposed:' + exposed.join(',');
  } catch (e) {
    checks.interfaces = 'unknown';
  }
  // Network: the parent listens on 127.0.0.1:<port>. Inside an isolated namespace the
  // connection must fail. If it succeeds, the sandbox is not isolated.
  const net = require('net');
  const port = Number(payload.port);
  if (!port) { checks.net = 'not-probed'; done({ ok: true, checks }); return; }
  const sock = net.connect({ host: '127.0.0.1', port, timeout: 1500 });
  let finished = false;
  const finish = (v) => { if (!finished) { finished = true; checks.net = v; done({ ok: true, checks }); } };
  sock.on('connect', () => { sock.destroy(); finish('CONNECTED'); });
  sock.on('timeout', () => { sock.destroy(); finish('denied:timeout'); });
  sock.on('error', (e) => finish('denied:' + (e && e.code ? e.code : 'error')));
}

main();
