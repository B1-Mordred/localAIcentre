// Run against the staged Media Studio checkout. No network or browser required.
const { readFileSync } = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const assert = require("node:assert/strict");
const studio = path.resolve(process.argv[2] || "web/media-studio");
const ts = require(require.resolve("typescript", { paths: [studio] }));
const src = readFileSync(path.join(studio, "src/main.tsx"), "utf8");
const tree = ts.createSourceFile("main.tsx", src, ts.ScriptTarget.Latest);
const func = tree.statements.find(n => ts.isFunctionDeclaration(n) && n.name?.text === "watchWanGP");
assert.ok(func);
const code = ts.transpile(func.getText(tree), {target:ts.ScriptTarget.ES2022});
const settle = () => new Promise(resolve => setImmediate(resolve));

function client(behavior, snapshots = []) {
  const timers = new Map(), seen = [], messages = [];
  let onEvent, stream, next = 0, reads = 0, last;
  const job = {id:"job_x", state:"running"};
  const watch = vm.runInNewContext(code + "\nwatchWanGP", {
    AbortController, AbortSignal,
    TERMINAL_STATES: new Set(["completed", "cancelled", "failed", "expired", "recovery_required"]),
    setTimeout(cb, delay) { timers.set(++next, {cb, delay}); return next; },
    clearTimeout(id) { timers.delete(id); },
    streamJobEvents(row, signal, onJob) {
      stream = signal;
      onEvent = onJob;
      if (behavior === "closed") return Promise.resolve();
      if (behavior === "error") return Promise.reject(Error("offline"));
      return new Promise(() => {});
    },
    jobRoute(row, name) { return name + "/" + row.id; },
    apiClient: {async fetch(route, options) {
      last = {route, options};
      const response = snapshots[reads++];
      if (!response) throw Error("offline");
      if (typeof response === "function") return response();
      return {ok:response === 200, status:response, json:async () => job};
    }}
  });
  const stop = watch(job, (row, source) => seen.push([row.state, source]), text => messages.push(text));
  return {seen, messages, stop, stream, event: onEvent, timers, count:() => reads, last:() => last,
    async tick(ms) {
      assert.equal(timers.size, 1);
      const [id, {cb, delay}] = timers.entries().next().value;
      assert.equal(delay, ms);
      timers.delete(id);
      await cb();
      await settle();
    }
  };
}

test("events only until terminal; no timers or reads left", async () => {
  const x = client("events");
  x.event({id:"job_x", state:"running"});
  x.event({id:"job_x", state:"completed"});
  x.event({id:"job_x", state:"running"});
  assert.deepEqual(x.seen, [["running","event"],["completed","event"]]);
  assert.ok(x.stream.aborted);
  assert.equal(x.timers.size, 0);
  assert.equal(x.count(), 0);
});

test("stalled stream: one GET at a time; stop when switching jobs", async () => {
  const x = client("stalled", [200, 200]);
  await x.tick(12000);
  assert.ok(x.stream.aborted);
  assert.equal(x.last().route, "self/job_x");
  assert.equal(x.last().options.method ?? "GET", "GET");
  x.event({id:"job_x", state:"cancelled"});
  assert.deepEqual(x.seen, [["running","refresh"]]);
  await x.tick(4000);
  x.stop();
  assert.equal(x.count(), 2);
  assert.equal(x.timers.size, 0);
  assert.ok(x.last().options.signal.aborted);
});

test("EOF, HTTP errors, access loss and retries stay read-only", async () => {
  for (const behavior of ["closed","error"]) {
    for (const status of [401,403,404]) {
      const x = client(behavior, [500, null, 200, status]);
      await settle();
      await x.tick(10000);
      await x.tick(10000);
      await x.tick(4000);
      assert.equal(x.timers.size, 0);
      assert.equal(x.count(), 4);
      assert.equal(x.seen.length, 1);
      assert.match(x.messages.at(-1), /Access unavailable/);
    }
  }
});

test("race: aborted or wrong job never overwrites the active job", async () => {
  let finish;
  const x = client("error", [() => new Promise(resolve => {finish = resolve;})]);
  await settle();
  x.stop();
  finish({ok:true, status:200, json:async () => ({id:"job_x", state:"completed"})});
  await settle();
  assert.equal(x.seen.length, 0);
  assert.equal(x.timers.size, 0);
  const y = client("events");
  y.event({id:"job_other", state:"completed"});
  assert.equal(y.seen.length, 0);
  y.stop();
});
