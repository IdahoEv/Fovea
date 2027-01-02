import assert from "node:assert/strict";
import { test } from "node:test";

import { ListMode, listAction } from "../../assets/js/list-mode.js";
import { TriagePanel } from "../../assets/js/triage-panel.js";

const entry = (id) => ({ key: id, session_id: id, name: id, host: "h1", project: "acme/widget" });
const panelOf = (target) =>
  new TriagePanel(async () => ({ code: 0, stdout: JSON.stringify(target), stderr: "" }));

test("resuming opens a tab that runs the resume command and stays open on failure", async () => {
  const panel = panelOf({ terminal: "", resumable: "yes", command: "c" });
  assert.deepEqual(await panel.resume(entry("a")), {
    argv: ["fovea", "resume", "a", "--host", "h1", "--hold"],
    name: "a",
    space: "Fovea widget",
  });
});

test("resuming a session with a live view opens that view", async () => {
  assert.deepEqual(await panelOf({ terminal: "t2" }).resume(entry("a")), { terminal: "t2" });
});

test("resuming a running session only warns", async () => {
  const panel = panelOf({ terminal: "", resumable: "", reason: "r", warning: "second copy", command: "c" });
  assert.deepEqual(await panel.resume(entry("a")), {});
  assert.deepEqual(panel.notice, { title: "a", lines: ["r", "second copy", "c"] });
});

test("a click on a resumable row offers resume on its notice instead of starting it", async () => {
  const panel = panelOf({ terminal: "", resumable: "yes", reason: "ended", command: "c" });
  assert.deepEqual(await panel.jump(entry("a")), {});
  assert.deepEqual(panel.notice.resume, entry("a"));
});

test("r resumes the row under the cursor", () => {
  assert.equal(listAction("r"), "resume");
  const resumed = [];
  const panel = { confirmation: null, detailOpen: () => false };
  const mode = new ListMode(panel, { expanded: new Set(), peeked: new Set() }, {
    rows: () => [{ entry: entry("a") }],
    reveal: () => {},
    resume: (e) => resumed.push(e.key),
  });
  mode.cursor = "a";
  mode.press("r");
  assert.deepEqual(resumed, ["a"]);
});
