import assert from "node:assert/strict";
import { test } from "node:test";

import { ListMode, listAction, startKey, stepKey } from "../../assets/js/list-mode.js";
import { TriagePanel, visibleRows } from "../../assets/js/triage-panel.js";

const entry = (id, extra = {}) => ({ key: id, session_id: id, name: id, ...extra });

// A list of `entries`, with a host that records what list mode asks of it.
function setup(entries = [entry("a"), entry("b", { terminal: "t2", detail_id: "b", remove_id: "b" }), entry("c")], { now = { pane: "p1", terminal: "t2" } } = {}) {
  const panel = new TriagePanel(async () => ({ code: 0, stdout: "{}", stderr: "" }));
  const opened = { expanded: new Set(), peeked: new Set() };
  const rows = () => visibleRows([{ title: "", entries }], opened.expanded);
  const calls = [];
  const record = (name, of = (x) => x) => (x) => calls.push([name, of(x)]);
  const mode = new ListMode(panel, opened, {
    rows,
    focused: () => now,
    takeKeyboard: () => calls.push(["takeKeyboard"]),
    focusPane: record("focusPane"),
    reveal: record("reveal"),
    jump: record("jump", (e) => e.key),
    show: record("show", (e) => e.key),
    openRemove: record("openRemove", (e) => e.key),
  });
  const asked = (name) => calls.filter(([n]) => n === name).map(([, value]) => value);
  return { panel, opened, mode, calls, asked };
}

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
    ["up", "k", "down", "j", "enter", "right", "left", "escape", "x", "i", "q", "cmd-j"].map(listAction),
    ["up", "up", "down", "down", "open", "more", "less", "leave", "remove", "detail", null, null],
  );
});

test("entering takes the keyboard and puts the cursor on the session on screen", () => {
  const { mode, panel, calls, asked } = setup();
  panel.detail = [];
  panel.confirmation = { busy: false };
  mode.enter();
  assert.deepEqual([mode.active, mode.cursor], [true, "b"]);
  assert.deepEqual([panel.detail, panel.confirmation], [null, null]);
  assert.deepEqual(asked("reveal"), [1]);
  assert.equal(calls.at(-1)[0], "takeKeyboard");
});

test("arrows move the cursor and bring its row into view", () => {
  const { mode, asked } = setup();
  mode.enter();
  assert.equal(mode.press("down"), true);
  assert.equal(mode.cursor, "c");
  mode.press("k");
  mode.press("k");
  assert.equal(mode.cursor, "a");
  assert.deepEqual(asked("reveal"), [1, 2, 1, 0]);
});

test("a key list mode has no use for is left to others", () => {
  const { mode, calls } = setup();
  mode.enter();
  const before = calls.length;
  assert.equal(mode.press("q"), false);
  assert.equal(calls.length, before);
});

test("enter, x and i act on the row under the cursor", () => {
  const { mode, asked } = setup();
  mode.enter();
  for (const key of ["enter", "x", "i"]) mode.press(key);
  assert.deepEqual([asked("jump"), asked("openRemove"), asked("show")], [["b"], ["b"], ["b"]]);
});

test("the key's UI context reaches whatever a key starts", () => {
  const seen = [];
  const { mode } = setup();
  for (const name of ["jump", "openRemove", "show"]) mode.host[name] = (_entry, context) => seen.push(context);
  mode.enter();
  for (const key of ["enter", "x", "i"]) mode.press(key, key);
  assert.deepEqual(seen, ["enter", "x", "i"]);
});

test("x and i do nothing on a row that offers neither", () => {
  const { mode, asked } = setup([entry("a")]);
  mode.enter();
  mode.press("x");
  mode.press("i");
  assert.deepEqual([asked("openRemove"), asked("show")], [[], []]);
});

test("right and left open and close the row's detail and helpers", () => {
  const { mode, opened } = setup();
  mode.enter();
  mode.press("right");
  assert.deepEqual([[...opened.peeked], [...opened.expanded]], [["b"], ["b"]]);
  mode.press("left");
  assert.deepEqual([[...opened.peeked], [...opened.expanded]], [[], []]);
});

test("escape hands the keyboard back to the pane it came from", () => {
  const { mode, asked } = setup();
  mode.enter();
  mode.press("escape");
  assert.equal(mode.active, false);
  assert.deepEqual(asked("focusPane"), ["p1"]);
});

test("escape stays in the list when there is no pane to return to", () => {
  const { mode, asked } = setup(undefined, { now: null });
  mode.enter();
  mode.press("escape");
  assert.equal(mode.active, true);
  assert.deepEqual(asked("focusPane"), []);
});

test("under the dialog or the detail only escape acts, and it closes them", () => {
  for (const cover of [(p) => (p.confirmation = { busy: false }), (p) => (p.detail = []), (p) => (p.showing = true)]) {
    const { mode, panel, asked } = setup();
    mode.enter();
    cover(panel);
    for (const key of ["down", "enter", "x", "i"]) assert.equal(mode.press(key), true);
    assert.deepEqual([mode.cursor, asked("jump"), asked("openRemove"), asked("show")], ["b", [], [], []]);
    mode.press("escape");
    assert.deepEqual([panel.confirmation, panel.detailOpen(), mode.active], [null, false, true]);
    assert.deepEqual(asked("focusPane"), []);
  }
});

test("losing the keyboard ends list mode, except to the dialog or detail text", () => {
  const { mode, panel } = setup();
  mode.enter();
  assert.equal(mode.sync(true), true);
  assert.equal(mode.lost(false), true);
  assert.equal(mode.lost(true), false);
  for (const [cover, up, down] of [["detail", [], null], ["confirmation", {}, null], ["showing", true, false]]) {
    panel[cover] = up;
    assert.deepEqual([mode.sync(false), mode.active], [false, true]);
    assert.equal(mode.lost(false), false);
    panel[cover] = down;
  }
  assert.deepEqual([mode.sync(false), mode.active], [false, false]);
  assert.equal(mode.lost(false), false);
});

test("losing the keyboard while the detail loads still redraws, to drop the key hints", () => {
  const { mode, panel } = setup();
  mode.enter();
  mode.sync(true);
  panel.showing = true;
  assert.equal(mode.lost(false), true);
  mode.sync(false);
  assert.deepEqual([mode.lost(false), mode.active], [false, true]);
});

test("jumping away ends list mode", () => {
  const { mode } = setup();
  mode.enter();
  mode.end();
  assert.equal(mode.active, false);
});
