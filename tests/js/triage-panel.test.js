import assert from "node:assert/strict";
import { test } from "node:test";

import { TriagePanel, detailHtml, listAction, sectionsOf, startKey, stepKey, tagChars, visibleRows } from "../../assets/js/triage-panel.js";

const entry = (id, extra = {}) => ({
  key: id, session_id: id, detail_id: id, name: id, host: "h1", project: "acme/a", stale: false, ...extra,
});
const ok = (value) => ({ code: 0, stdout: typeof value === "string" ? value : JSON.stringify(value), stderr: "" });
const failed = (stderr) => ({ code: 1, stdout: "", stderr });
const payload = (...entries) => ({
  projects: ["acme/a", "acme/b"],
  hosts: ["h1", "h2"],
  sections: [{ title: "", stale: false, entries }],
});
const titles = (sections) => sections.map((s) => [s.title, s.entries.map((e) => e.key)]);

// A runner whose commands finish only when the test says so.
function held() {
  const calls = [];
  const run = (args) => new Promise((resolve, reject) => calls.push({ args, resolve, reject }));
  return { calls, run };
}

test("groups keep first-seen order, name what is missing, and put stale entries last", () => {
  const data = payload(
    entry("old", { stale: true, project: "acme/b" }),
    entry("b", { project: "acme/b" }),
    entry("none", { project: "" }),
    entry("a"),
    entry("b2", { project: "acme/b" }),
  );
  assert.deepEqual(titles(sectionsOf(data, { group: "project" })), [
    ["acme/b", ["b", "b2"]],
    ["(no project)", ["none"]],
    ["acme/a", ["a"]],
    ["Stale", ["old"]],
  ]);
});

test("project and host filters combine, and nothing left is no section", () => {
  const data = payload(entry("a"), entry("b", { project: "acme/b" }), entry("c", { host: "h2" }));
  assert.deepEqual(titles(sectionsOf(data, { project: "acme/a", host: "h2" })), [["", ["c"]]]);
  assert.deepEqual(sectionsOf(data, { project: "acme/b", host: "h2" }), []);
});

test("changing a filter runs no command and cycles back to everything", async () => {
  let runs = 0;
  const panel = new TriagePanel(async () => (runs++, ok(payload(entry("a"), entry("b", { project: "acme/b" })))));
  await panel.read();
  const seen = [];
  for (let i = 0; i < 3; i++) {
    panel.cycle("project");
    seen.push([panel.filter.project, panel.sections().flatMap((s) => s.entries.map((e) => e.key))]);
  }
  panel.cycle("group");
  assert.deepEqual(seen, [["acme/a", ["a"]], ["acme/b", ["b"]], ["", ["a", "b"]]]);
  assert.equal(panel.filter.group, "project");
  assert.equal(runs, 1);
});

test("a failed or unreadable refresh keeps the last good list beside its error", async () => {
  const replies = [ok(payload(entry("a"))), failed("hc is down\n"), ok("not json"), ok(payload(entry("b")))];
  const panel = new TriagePanel(async () => replies.shift());
  await panel.read();
  await panel.read();
  assert.equal(panel.error, "hc is down");
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
  await panel.read();
  assert.notEqual(panel.error, "");
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
  await panel.read();
  assert.equal(panel.error, "");
  assert.deepEqual(titles(panel.sections()), [["", ["b"]]]);
});

// Lets every promise that can settle without a reply do so.
const settle = () => new Promise((resolve) => setImmediate(resolve));
const commands = (calls) => calls.map((c) => c.args.join(" "));
const READ = "panel --no-refresh";
const REFRESH = "refresh --due";

test("a slow refresh does not hold up reads, and each loop skips ticks while it is active", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const refresh = panel.refresh();
  const read = panel.read();
  assert.equal(await panel.refresh(), false);
  assert.equal(await panel.read(), false);
  assert.deepEqual(commands(calls), [REFRESH, READ]);
  calls[1].resolve(ok(payload(entry("local"))));
  assert.equal(await read, true);
  assert.deepEqual(titles(panel.sections()), [["", ["local"]]]);

  calls[0].resolve(ok(""));
  await settle();
  assert.deepEqual(commands(calls), [REFRESH, READ, READ]);
  assert.equal(await panel.refresh(), false);
  calls[2].resolve(ok(payload(entry("local"), entry("remote"))));
  assert.equal(await refresh, true);
  assert.deepEqual(titles(panel.sections()), [["", ["local", "remote"]]]);
  assert.equal(calls.length, 3);
});

test("a refresh that ends during a read is followed by one more", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const refresh = panel.refresh();
  const read = panel.read();
  calls[0].resolve(ok(""));
  await settle();
  assert.equal(calls.length, 2);
  calls[1].resolve(ok(payload(entry("before"))));
  await read;
  await settle();
  assert.deepEqual(commands(calls), [REFRESH, READ, READ]);
  calls[2].resolve(ok(payload(entry("after"))));
  await refresh;
  assert.deepEqual(titles(panel.sections()), [["", ["after"]]]);
});

test("an unread host is no error, a refresh that breaks is, and both still read the list", async () => {
  const replies = [{ code: 1, stdout: "tower: not read", stderr: "" }, failed("bad settings\n"), new Error("timed out"), ok("")];
  const run = async (args) => {
    if (args[0] === "panel") return ok(payload(entry("a")));
    const reply = replies.shift();
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const panel = new TriagePanel(run);
  const seen = [];
  for (let i = 0; i < 4; i++) {
    panel.data = null;
    await panel.refresh();
    seen.push([panel.refreshError, panel.error, panel.sections().length]);
  }
  assert.deepEqual(seen, [["", "", 1], ["bad settings", "", 1], ["timed out", "", 1], ["", "", 1]]);
});

test("a tick during a read is skipped, and a runner that throws does not block the next one", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const first = panel.read();
  assert.equal(await panel.read(), false);
  assert.equal(calls.length, 1);
  calls[0].reject(new Error("timed out"));
  assert.equal(await first, true);
  assert.equal(panel.error, "timed out");
  const second = panel.read();
  assert.equal(calls.length, 2);
  calls[1].resolve(ok(payload()));
  await second;
  assert.equal(panel.error, "");
});

test("an earlier jump never takes focus from a later one", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const slow = panel.jump(entry("slow"));
  const fast = panel.jump(entry("fast"));
  calls[1].resolve(ok({ terminal: "t2" }));
  assert.deepEqual(await fast, { terminal: "t2" });
  calls[0].resolve(ok({ terminal: "t1" }));
  assert.equal(await slow, null);
  assert.deepEqual(calls[0].args, ["jump", "slow", "--host", "h1", "--json"]);
});

test("a jump to a session with no pane asks for one to be opened", async () => {
  const argv = ["claude", "attach", "j7"];
  const panel = new TriagePanel(async () => ok({ terminal: "", argv, folder: "/w", reason: "none", command: "c" }));
  const found = await panel.jump(entry("a", { project: "owner/repo" }));
  assert.deepEqual(found, { argv, folder: "/w", name: "a", space: "Fovea repo" });
  assert.equal(panel.notice, null);
  assert.equal((await panel.jump(entry("b", { project: "" }))).space, "Fovea");
});

test("a jump without a terminal leaves a notice", async () => {
  const panel = new TriagePanel(async () => ok({ terminal: "", reason: "stopped", warning: "", command: "resume" }));
  assert.deepEqual(await panel.jump(entry("a")), {});
  assert.deepEqual(panel.notice, { title: "a", lines: ["stopped", "resume"] });
  assert.deepEqual(await panel.jump(entry("b", { session_id: "" })), {});
  assert.deepEqual(panel.notice.lines, ["no session to jump to"]);
});

test("closing the detail drops a show that is still running", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const late = panel.show(entry("a"));
  panel.closeDetail();
  calls[0].resolve(ok([{ text: "late" }]));
  assert.equal(await late, false);
  assert.equal(panel.detail, null);
});

test("a shown detail is the rows fovea gave, and a failure is one row of its message", async () => {
  const replies = [ok([{ label: "status", value: "idle" }]), failed("no such entry\n")];
  const calls = [];
  const panel = new TriagePanel(async (args) => (calls.push(args), replies.shift()));
  await panel.show(entry("a"));
  assert.deepEqual(panel.detail, [{ label: "status", value: "idle" }]);
  assert.deepEqual(calls[0], ["show", "a", "--host", "h1", "--table"]);
  await panel.show(entry("a"));
  assert.deepEqual(panel.detail, [{ text: "no such entry" }]);
});

test("detail HTML puts neighbouring pairs in one table and escapes every value", () => {
  const html = detailHtml([
    { text: "a <b> & c" },
    { label: "goal", value: "<x>" },
    { label: "cwd", value: "/tmp" },
    { text: "session s" },
    { label: "id", value: "s" },
  ]);
  assert.equal(
    html,
    "<p>a &lt;b&gt; &amp; c</p>" +
      "<table><tr><td>goal</td><td>&lt;x&gt;</td></tr><tr><td>cwd</td><td>/tmp</td></tr></table>" +
      "<p>session s</p>" +
      "<table><tr><td>id</td><td>s</td></tr></table>",
  );
});

test("the tags column is as wide as the longest tags of any row, helpers included", () => {
  const sections = [
    { entries: [entry("a", { tags: "[WIP]" }), entry("b", { helpers: [entry("h", { tags: "[L2✓ G1][PR]" })] })] },
    { entries: [entry("c", { tags: "" })] },
  ];

  assert.equal(tagChars(sections), 12);
  assert.equal(tagChars([]), 0);
});

const places = (rows) => rows.map((r) => [r.entry.key, r.child]);

test("visible rows follow the drawn order, counting section titles and only the helpers shown", () => {
  const helpers = [entry("quiet"), entry("alert", { always_shown: true })];
  const sections = [
    { title: "one", entries: [entry("a", { helpers })] },
    { title: "Stale", entries: [entry("b")] },
  ];
  assert.deepEqual(places(visibleRows(sections, new Set())), [["a", 1], ["alert", 2], ["b", 4]]);
  assert.deepEqual(places(visibleRows(sections, new Set(["a"]))), [["a", 1], ["quiet", 2], ["alert", 3], ["b", 5]]);
  assert.deepEqual(places(visibleRows([{ title: "", entries: [entry("a")] }], new Set())), [["a", 0]]);
});

test("the list opens on the focused terminal's row, else the last row used, else the first", () => {
  const rows = visibleRows([{ title: "", entries: [entry("a"), entry("b", { terminal: "t2" }), entry("c")] }], new Set());
  assert.equal(startKey(rows, "t2", "c"), "b");
  assert.equal(startKey(rows, "t9", "c"), "c");
  assert.equal(startKey(rows, null, "gone"), "a");
  assert.equal(startKey([], "t2", "c"), "");
});

test("moving stops at either end, and a row that has gone restarts at the top", () => {
  const rows = visibleRows([{ title: "", entries: [entry("a"), entry("b")] }], new Set());
  assert.deepEqual([stepKey(rows, "a", 1), stepKey(rows, "b", 1), stepKey(rows, "a", -1)], ["b", "b", "a"]);
  assert.equal(stepKey(rows, "gone", 1), "a");
  assert.equal(stepKey([], "a", 1), "");
});

test("list keys take arrows or j and k, and leave other keys alone", () => {
  assert.deepEqual(
    ["up", "k", "down", "j", "enter", "right", "left", "escape", "x", "cmd-j"].map(listAction),
    ["up", "up", "down", "down", "open", "more", "less", "leave", null, null],
  );
});
