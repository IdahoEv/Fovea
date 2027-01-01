import assert from "node:assert/strict";
import { test } from "node:test";

import { TriagePanel, alertKey, detailHtml, sectionsOf, tagChars, visibleRows } from "../../assets/js/triage-panel.js";

const entry = (id, extra = {}) => ({
  key: id, session_id: id, detail_id: id, name: id, host: "h1", project: "acme/a", stale: false, ...extra,
});
const ok = (value) => ({ code: 0, stdout: typeof value === "string" ? value : JSON.stringify(value), stderr: "" });
const failed = (stderr) => ({ code: 1, stdout: "", stderr });
const payload = (...entries) => ({
  projects: ["acme/a", "acme/b"],
  hosts: [{ id: "h1", name: "laptop" }, { id: "h2", name: "tower" }],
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

test("grouping by agent and kind names missing agents, keeps helpers nested, and puts stale entries last", () => {
  const data = payload(
    entry("old", { stale: true, agent: "codex", kind: "worktree" }),
    entry("w", { agent: "claude", kind: "workstream", helpers: [entry("h1", { agent: "codex", kind: "helper" })] }),
    entry("u", { agent: "claude?", kind: "standalone" }),
    entry("none", { agent: "", kind: "worktree" }),
    entry("s", { agent: "codex", kind: "standalone" }),
  );
  assert.deepEqual(titles(sectionsOf(data, { group: "agent" })), [
    ["claude", ["w", "u"]],
    ["(no agent)", ["none"]],
    ["codex", ["s"]],
    ["Stale", ["old"]],
  ]);
  assert.deepEqual(titles(sectionsOf(data, { group: "kind" })), [
    ["workstream", ["w"]],
    ["standalone", ["u", "s"]],
    ["worktree", ["none"]],
    ["Stale", ["old"]],
  ]);
});

test("group control cycles through none, project, host, agent, and kind without a new read", async () => {
  let runs = 0;
  const panel = new TriagePanel(async () => (runs++, ok(payload(entry("a", { agent: "claude", kind: "standalone" })))));
  await panel.read();
  const seen = [];
  for (let i = 0; i < 5; i++) {
    panel.cycle("group");
    seen.push(panel.filter.group);
  }
  assert.deepEqual(seen, ["project", "host", "agent", "kind", ""]);
  assert.equal(runs, 1);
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

test("a jump to a viewable session on another host names the machine to open it on", async () => {
  const argv = ["claude", "attach", "j7"];
  const panel = new TriagePanel(async () => ok({ terminal: "", argv, folder: "/w", machine: "tower" }));
  const found = await panel.jump(entry("a", { project: "owner/repo" }));
  assert.deepEqual(found, { argv, folder: "/w", machine: "tower", name: "a", space: "Fovea repo" });
});

test("a jump without a terminal leaves a notice", async () => {
  const panel = new TriagePanel(async () => ok({ terminal: "", reason: "stopped", warning: "", command: "resume" }));
  assert.deepEqual(await panel.jump(entry("a")), {});
  assert.deepEqual(panel.notice, { title: "a", lines: ["stopped", "resume"] });
  assert.deepEqual(await panel.jump(entry("b", { session_id: "", detail_id: "/w/repo" })), {});
  assert.deepEqual(panel.notice.lines, ["no session to jump to"]);
});

test("a jump on a workstream without a session asks fovea about the workstream", async () => {
  const calls = [];
  const panel = new TriagePanel(async (args) => {
    calls.push(args);
    return ok({ terminal: "", reason: "this workstream has no agent", command: "fovea takeover" });
  });
  await panel.jump(entry("a", { session_id: "", detail_id: "ws-1" }));
  assert.deepEqual(calls, [["jump", "ws-1", "--host", "h1", "--json"]]);
  assert.deepEqual(panel.notice.lines, ["this workstream has no agent", "fovea takeover"]);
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

test("a detail still loading counts as open, so it can be backed out of", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const shown = panel.show(entry("a"));
  assert.equal(panel.detailOpen(), true);
  panel.closeDetail();
  assert.equal(panel.detailOpen(), false);
  calls[0].resolve(ok([{ text: "late" }]));
  assert.equal(await shown, false);
  assert.equal(panel.detailOpen(), false);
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

const removable = (id, extra = {}) => entry(id, { remove_id: id, ...extra });
const choice = (action, extra = {}) => ({
  action, label: action[0].toUpperCase() + action.slice(1), default: false, runnable: true,
  summary: "", warnings: [], confirm: "", command: "", ...extra,
});

test("show hidden toggles the panel read and back", async () => {
  const seen = [];
  const replies = [
    ok(payload(removable("a"))),
    ok(payload(removable("a"), removable("b", { hidden: true }))),
    ok(payload(removable("a"))),
  ];
  const panel = new TriagePanel(async (args) => (seen.push(args.join(" ")), replies.shift()));
  await panel.read();
  assert.equal(await panel.toggleShowHidden(), true);
  assert.equal(seen[1], "panel --no-refresh --show-hidden");
  assert.deepEqual(titles(panel.sections()), [["", ["a", "b"]]]);
  await panel.toggleShowHidden();
  assert.equal(seen[2], "panel --no-refresh");
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
});

test("opening a remove confirmation plans choices and preselects the default", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const opened = panel.openRemove(removable("a"));
  assert.deepEqual(calls[0].args, ["remove", "a", "--host", "h1", "--plan"]);
  calls[0].resolve(ok({
    id: "a", default: "drop",
    choices: [choice("hide"), choice("drop", { default: true, confirm: "abc123" })],
  }));
  assert.equal(await opened, true);
  assert.equal(panel.confirmation.choice, "drop");
  assert.equal(panel.selectedChoice().confirm, "abc123");
  assert.equal(panel.selectChoice("hide"), true);
  assert.equal(panel.selectChoice("missing"), false);
  assert.equal(panel.confirmation.choice, "hide");
});

test("confirming sends the plan digest, closes, notes output, and refreshes the list", async () => {
  const seen = [];
  const replies = [
    ok({ id: "a", default: "drop", choices: [choice("drop", { default: true, confirm: "abc123" })] }),
    ok("dropped: a\ncleaned up\n"),
    ok(payload(removable("b"))),
  ];
  const panel = new TriagePanel(async (args) => (seen.push(args.join(" ")), replies.shift()));
  await panel.openRemove(removable("a"));
  assert.equal(await panel.confirmRemove(), true);
  assert.equal(seen[1], "remove a --host h1 --action drop --confirm abc123");
  assert.equal(panel.confirmation, null);
  assert.deepEqual(panel.notice, { title: "Drop: a", lines: ["dropped: a", "cleaned up"] });
  assert.deepEqual(titles(panel.sections()), [["", ["b"]]]);
});

test("a non-runnable choice cannot be selected or confirmed", async () => {
  const seen = [];
  const panel = new TriagePanel(async (args) => {
    seen.push(args.join(" "));
    return ok({
      id: "a", default: "command",
      choices: [choice("command", { default: true, runnable: false, command: "fovea dismiss a" })],
    });
  });
  await panel.openRemove(removable("a"));
  assert.equal(panel.selectChoice("command"), false);
  assert.equal(await panel.confirmRemove(), false);
  assert.deepEqual(seen, ["remove a --host h1 --plan"]);
});

test("a choice cannot be switched while its action is running", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const opened = panel.openRemove(removable("a"));
  calls[0].resolve(ok({
    id: "a", default: "dismiss",
    choices: [choice("dismiss", { default: true }), choice("hide")],
  }));
  await opened;
  const running = panel.confirmRemove();
  assert.equal(panel.confirmation.busy, true);
  assert.equal(panel.selectChoice("hide"), false);
  assert.equal(panel.confirmation.choice, "dismiss");
  calls[1].resolve({ code: 1, stdout: "", stderr: "error: no session record a\n" });
  assert.equal(await running, false);
  assert.equal(panel.confirmation.choice, "dismiss");
  assert.match(panel.confirmation.error, /no session record/);
});

test("a refused drop shows its error and plans again with the fresh digest", async () => {
  const seen = [];
  const replies = [
    ok({
      id: "a", default: "hide",
      choices: [choice("hide", { default: true }), choice("drop", { confirm: "old123" })],
    }),
    { code: 3, stdout: "", stderr: "refused: the summary above replaces the one you approved. --confirm new456\n" },
    ok({
      id: "a", default: "hide",
      choices: [choice("hide", { default: true }), choice("drop", { confirm: "new456" })],
    }),
  ];
  const panel = new TriagePanel(async (args) => (seen.push(args.join(" ")), replies.shift()));
  await panel.openRemove(removable("a"));
  assert.equal(panel.selectChoice("drop"), true);
  assert.equal(await panel.confirmRemove(), false);
  assert.equal(seen[1], "remove a --host h1 --action drop --confirm old123");
  assert.equal(seen[2], "remove a --host h1 --plan");
  assert.equal(panel.selectedChoice().action, "drop");
  assert.equal(panel.selectedChoice().confirm, "new456");
  assert.match(panel.confirmation.error, /new456/);
  assert.match(panel.notice.lines[0], /refused/);
});

test("closing the confirmation is ignored while an action is running", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const opening = panel.openRemove(removable("a"));
  calls[0].resolve(ok({ id: "a", default: "dismiss", choices: [choice("dismiss", { default: true })] }));
  await opening;
  const confirming = panel.confirmRemove();
  await settle();
  assert.deepEqual(commands(calls), ["remove a --host h1 --plan", "remove a --host h1 --action dismiss"]);
  assert.equal(panel.closeRemove(), false);
  assert.notEqual(panel.confirmation, null);
  calls[1].resolve(ok("dismissed: a\n"));
  await settle();
  assert.equal(calls.length, 3);
  assert.equal(commands(calls)[2], READ);
  calls[2].resolve(ok(payload(removable("b"))));
  assert.equal(await confirming, true);
  assert.equal(panel.confirmation, null);
  assert.deepEqual(panel.notice, { title: "Dismiss: a", lines: ["dismissed: a"] });
});

test("a non-runnable default is skipped for the first runnable choice", async () => {
  const panel = new TriagePanel(async () => ok({
    id: "a", default: "finish",
    choices: [choice("finish", { default: true, runnable: false }), choice("hide")],
  }));
  await panel.openRemove(removable("a"));
  assert.equal(panel.confirmation.choice, "hide");
  assert.equal(panel.selectedChoice().runnable, true);
});

test("a shortcut-ticketed workstream finishes with the finish-closed choice", async () => {
  const seen = [];
  const replies = [
    ok({
      id: "a", default: "finish-closed",
      choices: [
        choice("finish-closed", { default: true, label: "Finish (ticket closed)" }),
        choice("finish"),
        choice("hide"),
      ],
    }),
    ok("Finished\n"),
    ok(payload(removable("b"))),
  ];
  const panel = new TriagePanel(async (args) => (seen.push(args.join(" ")), replies.shift()));
  await panel.openRemove(removable("a"));
  assert.equal(await panel.confirmRemove(), true);
  assert.equal(seen[1], "remove a --host h1 --action finish-closed");
  assert.deepEqual(titles(panel.sections()), [["", ["b"]]]);
});

test("a failed non-drop action keeps the confirmation open with its error", async () => {
  const replies = [
    ok({ id: "a", default: "dismiss", choices: [choice("dismiss", { default: true })] }),
    { code: 1, stdout: "", stderr: "error: no session record a\n" },
  ];
  const panel = new TriagePanel(async () => replies.shift());
  await panel.openRemove(removable("a"));
  assert.equal(await panel.confirmRemove(), false);
  assert.equal(panel.confirmation.error, "error: no session record a");
  assert.equal(panel.notice.lines[0], "error: no session record a");
});

test("a superseded or closed plan never replaces the current confirmation", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const first = panel.openRemove(removable("a"));
  panel.closeRemove();
  calls[0].resolve(ok({ id: "a", default: "hide", choices: [choice("hide", { default: true })] }));
  assert.equal(await first, false);
  assert.equal(panel.confirmation, null);

  const second = panel.openRemove(removable("a"));
  const third = panel.openRemove(removable("b"));
  calls[2].resolve(ok({ id: "b", default: "hide", choices: [choice("hide", { default: true })] }));
  assert.equal(await third, true);
  calls[1].resolve(ok({ id: "a", default: "drop", choices: [choice("drop", { default: true })] }));
  assert.equal(await second, false);
  assert.equal(panel.confirmation.entry.key, "b");
  assert.equal(panel.confirmation.choice, "hide");
});

test("a failed plan leaves the error in the confirmation", async () => {
  const panel = new TriagePanel(async () => failed("no row found\n"));
  assert.equal(await panel.openRemove(removable("gone")), false);
  assert.equal(panel.confirmation.error, "no row found");
  assert.equal(panel.confirmation.plan, null);
});

test("unhide runs the action and refreshes the list", async () => {
  const seen = [];
  const replies = [ok("unhidden: a\n"), ok(payload(removable("a")))];
  const panel = new TriagePanel(async (args) => (seen.push(args.join(" ")), replies.shift()));
  assert.equal(await panel.unhide(removable("a", { hidden: true })), true);
  assert.equal(seen[0], "remove a --host h1 --action unhide");
  assert.deepEqual(panel.notice, { title: "a", lines: ["unhidden: a"] });
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
  assert.equal(seen[1], "panel --no-refresh");
});

test("confirming an action waits for an in-flight read and reloads the fresh list", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const opening = panel.openRemove(removable("a"));
  calls[0].resolve(ok({ id: "a", default: "hide", choices: [choice("hide", { default: true })] }));
  await opening;
  const stale = panel.read();
  const confirming = panel.confirmRemove();
  await settle();
  assert.deepEqual(commands(calls), ["remove a --host h1 --plan", READ, "remove a --host h1 --action hide"]);
  calls[2].resolve(ok("hidden: a\n"));
  await settle();
  assert.equal(calls.length, 3);
  calls[1].resolve(ok(payload(removable("a"), removable("b"))));
  await stale;
  await settle();
  assert.equal(calls.length, 4);
  assert.equal(commands(calls)[3], READ);
  calls[3].resolve(ok(payload(removable("b"))));
  assert.equal(await confirming, true);
  assert.deepEqual(titles(panel.sections()), [["", ["b"]]]);
});

test("unhiding also waits for an in-flight read and reloads the fresh list", async () => {
  const { calls, run } = held();
  const panel = new TriagePanel(run);
  const stale = panel.read();
  const unhiding = panel.unhide(removable("a", { hidden: true }));
  await settle();
  assert.deepEqual(commands(calls), [READ, "remove a --host h1 --action unhide"]);
  calls[1].resolve(ok("unhidden: a\n"));
  await settle();
  assert.equal(calls.length, 2);
  calls[0].resolve(ok(payload()));
  await stale;
  await settle();
  assert.equal(calls.length, 3);
  assert.equal(commands(calls)[2], READ);
  calls[2].resolve(ok(payload(removable("a"))));
  assert.equal(await unhiding, true);
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
});

test("a read that never settles is given up, and its late reply is ignored", async () => {
  const { calls, run } = held();
  let time = 0;
  const panel = new TriagePanel(run, () => time);
  const hung = panel.read();
  time = 64_000;
  assert.equal(await panel.read(), false);
  time = 66_000;
  const next = panel.read();
  await hung;
  assert.equal(await panel.read(), false);
  calls[1].resolve(ok(payload(entry("new"))));
  assert.equal(await next, true);
  calls[0].resolve(ok(payload(entry("old"))));
  await settle();
  assert.deepEqual(titles(panel.sections()), [["", ["new"]]]);
});

test("a refresh that never settles does not stop later ones", async () => {
  const { calls, run } = held();
  let time = 0;
  const panel = new TriagePanel(run, () => time);
  const hung = panel.refresh();
  time = 89_000;
  assert.equal(await panel.refresh(), false);
  time = 91_000;
  const next = panel.refresh();
  calls[1].resolve(ok(""));
  await settle();
  calls[2].resolve(ok(payload(entry("new"))));
  assert.equal(await next, true);
  calls[0].resolve(failed("late"));
  assert.equal(await hung, false);
  assert.equal(panel.refreshError, "");
});

test("a host filter survives the host changing its name, and is labelled by the current one", async () => {
  const named = (name) => ok({ ...payload(entry("a", { host_name: name })), hosts: [{ id: "h1", name }] });
  const replies = [named("laptop"), named("box")];
  const panel = new TriagePanel(async () => replies.shift());
  await panel.read();
  panel.cycle("host");
  assert.equal(panel.hostName(), "laptop");
  await panel.read();
  assert.equal(panel.hostName(), "box");
  assert.deepEqual(titles(panel.sections()), [["", ["a"]]]);
});

test("a filtered host with no rows left keeps its name in the label", async () => {
  const replies = [
    ok({ ...payload(entry("a")), hosts: [{ id: "h1", name: "laptop" }] }),
    ok({ ...payload(), hosts: [] }),
  ];
  const panel = new TriagePanel(async () => replies.shift());
  await panel.read();
  panel.cycle("host");
  await panel.read();
  assert.equal(panel.hostName(), "laptop");
  panel.cycle("host");
  assert.equal(panel.hostName(), "");
});

test("session-less alerts of different workstreams on one host are told apart", () => {
  const alert = (detail_id) => ({ host: "h1", session_id: "", detail_id });
  assert.notEqual(alertKey(alert("ws-a")), alertKey(alert("ws-b")));
  assert.equal(alertKey(null), "");
});
