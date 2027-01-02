import assert from "node:assert/strict";
import { test } from "node:test";

import { ListMode, listAction } from "../../assets/js/list-mode.js";
import { PARKED_KEY, sectionsOf, TriagePanel, visibleRows } from "../../assets/js/triage-panel.js";

const entry = (id, extra = {}) => ({ key: id, session_id: "", name: id, host: "h1", park_id: `ws-${id}`, ...extra });
const data = { sections: [{ title: "Parked", parked: true, entries: [entry("b", { parked: true })] }, { title: "", entries: [entry("a")] }] };

test("parked rows come last, in a section closed until opened", () => {
  const sections = sectionsOf(data);
  assert.deepEqual(sections.map((s) => s.title), ["", "Parked"]);
  assert.deepEqual(visibleRows(sections, new Set()).map((r) => r.entry.key), ["a", PARKED_KEY]);
  assert.deepEqual(visibleRows(sections, new Set([PARKED_KEY])).map((r) => r.entry.key), ["a", PARKED_KEY, "b"]);
});

function panelWith(result = { code: 0, stdout: "parked: ws-a", stderr: "" }) {
  const asked = [];
  const panel = new TriagePanel(async (args) => {
    asked.push(args);
    return args[0] === "panel" ? { code: 0, stdout: JSON.stringify({ sections: [], hosts: [] }), stderr: "" } : result;
  });
  return { panel, asked };
}

test("toggling parks an open row and unparks a parked one", async () => {
  const { panel, asked } = panelWith();
  await panel.togglePark(entry("a"));
  await panel.togglePark(entry("b", { parked: true }));
  assert.deepEqual(asked.filter((a) => a[0] !== "panel"), [["park", "ws-a", "--host", "h1"], ["unpark", "ws-b", "--host", "h1"]]);
});

test("a refused park says what to run", async () => {
  const { panel } = panelWith({ code: 3, stdout: "", stderr: "belongs to host x\nRun it there: fovea park ws-a" });
  assert.equal(await panel.togglePark(entry("a")), false);
  assert.match(panel.notice.lines.join(" "), /Run it there/);
});

test("p parks the row under the cursor, and enter opens the parked section", () => {
  assert.equal(listAction("p"), "park");
  const opened = { expanded: new Set(), peeked: new Set() };
  const parked = [];
  const mode = new ListMode(new TriagePanel(async () => ({})), opened, {
    rows: () => visibleRows(sectionsOf(data), opened.expanded),
    reveal: () => {},
    park: (e) => parked.push(e.key),
    jump: () => assert.fail("a section is not a session"),
  });
  mode.cursor = "a";
  mode.press("p");
  assert.deepEqual(parked, ["a"]);
  mode.cursor = PARKED_KEY;
  mode.press("enter");
  assert.ok(opened.expanded.has(PARKED_KEY));
  mode.press("enter");
  assert.ok(!opened.expanded.has(PARKED_KEY));
});
