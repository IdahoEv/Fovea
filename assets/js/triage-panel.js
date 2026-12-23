// State of a Triage List panel, for any UI: the last good read, the filter, and which request is current.
// `read` is the fast local loop and `refresh` the slow network one; the UI only decides when each ticks.
// The UI supplies `run(args)`, resolving to { code, stdout, stderr } of one `fovea` command.

export const GROUPS = ["", "project", "host"];

const next = (values, current) => values[(values.indexOf(current) + 1) % values.length];

// Mirrors `fovea panel --group-by --project --host`, so a click needs no new read.
export function sectionsOf(data, { group = "", project = "", host = "" } = {}) {
  const matches = (entry) => (!project || entry.project === project) && (!host || entry.host === host);
  const groups = new Map();
  const stale = [];
  for (const entry of data.sections.flatMap((section) => section.entries).filter(matches)) {
    if (entry.stale) {
      stale.push(entry);
      continue;
    }
    const title = group ? entry[group] || `(no ${group})` : "";
    if (!groups.has(title)) groups.set(title, []);
    groups.get(title).push(entry);
  }
  const sections = [...groups].map(([title, entries]) => ({ title, stale: false, entries }));
  return stale.length ? [...sections, { title: "Stale", stale: true, entries: stale }] : sections;
}

export const shownHelpers = (entry, expanded) =>
  (entry.helpers ?? []).filter((h) => expanded.has(entry.key) || h.always_shown);

// Rows as drawn, each with its position among the list's children, where section titles also count.
export function visibleRows(sections, expanded) {
  const rows = [];
  let child = 0;
  const add = (entry) => {
    rows.push({ entry, child: child++ });
    shownHelpers(entry, expanded).forEach(add);
  };
  for (const { title, entries } of sections) {
    if (title) child++;
    entries.forEach(add);
  }
  return rows;
}

// Where the keyboard starts: the session on screen, else where it was left.
export function startKey(rows, terminal, previous) {
  const at = (test) => rows.find(({ entry }) => test(entry))?.entry.key;
  return at((e) => terminal && e.terminal === terminal) ?? at((e) => e.key === previous) ?? rows[0]?.entry.key ?? "";
}

export function stepKey(rows, key, delta) {
  const from = rows.findIndex(({ entry }) => entry.key === key);
  const to = from < 0 ? 0 : Math.min(Math.max(from + delta, 0), rows.length - 1);
  return rows[to]?.entry.key ?? "";
}

const LIST_KEYS = { up: "up", k: "up", down: "down", j: "down", enter: "open", right: "more", left: "less", escape: "leave", x: "remove", i: "detail" };

export const listAction = (keystroke) => LIST_KEYS[keystroke] ?? null;

// In characters: each row lays out alone, so a shared column needs its width worked out here.
export function tagChars(sections) {
  const widest = (entries) =>
    entries.reduce((most, e) => Math.max(most, [...(e.tags ?? "")].length, widest(e.helpers ?? [])), 0);
  return widest(sections.flatMap((section) => section.entries));
}

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;" };
const escape = (value) => value.replace(/[&<>]/g, (c) => ESCAPES[c]);

// One document for the whole detail, so a selection can run across it.
export function detailHtml(rows) {
  let html = "";
  let open = false;
  for (const { label, value, text } of rows) {
    const paired = label !== undefined;
    if (paired !== open) html += paired ? "<table>" : "</table>";
    open = paired;
    html += paired ? `<tr><td>${escape(label)}</td><td>${escape(value)}</td></tr>` : `<p>${escape(text)}</p>`;
  }
  return open ? `${html}</table>` : html;
}

export class TriagePanel {
  constructor(run) {
    this.run = run;
    this.data = null;
    this.error = "";
    this.refreshError = "";
    this.notice = null;
    this.detail = null;
    this.filter = { group: "", project: "", host: "" };
    this.reading = null;
    this.refreshing = false;
    this.jumps = 0;
    this.shows = 0;
    this.showing = false;
    this.showHidden = false;
    this.confirmation = null;
    this.confirms = 0;
  }

  async fovea(args) {
    const result = await this.run(args);
    if (result.code !== 0) throw new Error(result.stderr.trim() || `fovea ${args[0]} failed`);
    return result.stdout;
  }

  panelArgs() {
    return ["panel", "--no-refresh", ...(this.showHidden ? ["--show-hidden"] : [])];
  }

  // False when another read is still running; that one's result stands.
  async read() {
    if (this.reading) return false;
    this.reading = this.load();
    await this.reading;
    this.reading = null;
    return true;
  }

  async load() {
    try {
      this.data = JSON.parse(await this.fovea(this.panelArgs()));
      this.error = "";
    } catch (e) {
      this.error = String(e.message ?? e);
    }
  }

  async toggleShowHidden() {
    this.showHidden = !this.showHidden;
    await this.reading;
    await this.read();
    return true;
  }

  // False when another refresh is still running.
  async refresh() {
    if (this.refreshing) return false;
    this.refreshing = true;
    this.refreshError = await this.refreshDue();
    // A read that started before the refresh ended may have missed its results.
    await this.reading;
    await this.read();
    this.refreshing = false;
    return true;
  }

  // A PR or host that could not be read fails the command, but the list marks those rows itself.
  async refreshDue() {
    try {
      const result = await this.run(["refresh", "--due"]);
      return result.code === 0 ? "" : result.stderr.trim();
    } catch (e) {
      return String(e.message ?? e);
    }
  }

  sections() {
    return this.data ? sectionsOf(this.data, this.filter) : [];
  }

  cycle(name) {
    const values = name === "group" ? GROUPS : ["", ...(this.data?.[`${name}s`] ?? [])];
    this.filter[name] = next(values, this.filter[name]);
  }

  // `{terminal}` to focus, `{argv, folder, name, space}` to open, `{}` with a notice to read, or null when a later
  // click took over.
  async jump(entry) {
    // A remote check is slow; an earlier click must not take focus from a later one.
    const asked = ++this.jumps;
    const note = (lines) => {
      this.notice = { title: entry.name, lines };
      return {};
    };
    if (!entry.session_id) return note(["no session to jump to"]);
    try {
      const target = JSON.parse(await this.fovea(["jump", entry.session_id, "--host", entry.host, "--json"]));
      if (asked !== this.jumps) return null;
      const { terminal, argv, folder } = target;
      if (!terminal && !argv?.length) return note([target.reason, target.warning, target.command].filter(Boolean));
      this.notice = null;
      if (terminal) return { terminal };
      const space = ["Fovea", entry.project?.split("/").pop()].filter(Boolean).join(" ");
      return { argv, folder, name: entry.name, space };
    } catch (e) {
      return asked === this.jumps ? note([String(e.message ?? e)]) : null;
    }
  }

  // False when a later request, or closing the detail, made this one moot.
  async show(entry) {
    const asked = ++this.shows;
    this.showing = true;
    let detail;
    try {
      detail = JSON.parse(await this.fovea(["show", entry.detail_id, "--host", entry.host, "--table"]));
    } catch (e) {
      detail = [{ text: String(e.message ?? e) }];
    }
    if (asked !== this.shows) return false;
    this.showing = false;
    this.detail = detail;
    return true;
  }

  // Also true while the detail is still being read.
  detailOpen() {
    return this.showing || this.detail !== null;
  }

  closeDetail() {
    this.shows++;
    this.showing = false;
    this.detail = null;
  }

  // The confirmation opens at once, then fills from `fovea remove <id> --plan`.
  async openRemove(entry) {
    const asked = ++this.confirms;
    this.confirmation = { entry, plan: null, choice: "", error: "", busy: false };
    return await this.loadPlan(asked, entry);
  }

  async loadPlan(asked, entry, preferred = "") {
    const args = ["remove", entry.remove_id, "--host", entry.host, "--plan"];
    try {
      const plan = JSON.parse(await this.fovea(args));
      if (asked !== this.confirms) return false;
      const wanted = preferred ? plan.choices.find((c) => c.action === preferred && c.runnable) : null;
      const chosen = wanted ?? plan.choices.find((c) => c.default && c.runnable)
        ?? plan.choices.find((c) => c.runnable) ?? plan.choices.find((c) => c.default) ?? plan.choices[0];
      this.confirmation = { entry, plan, choice: chosen ? chosen.action : "", error: "", busy: false };
      return true;
    } catch (e) {
      if (asked !== this.confirms) return false;
      this.confirmation = { entry, plan: null, choice: "", error: String(e.message ?? e), busy: false };
      return false;
    }
  }

  selectChoice(action) {
    const confirmation = this.confirmation;
    if (confirmation?.busy) return false;
    const found = confirmation?.plan?.choices.find((c) => c.action === action && c.runnable);
    if (!found) return false;
    confirmation.choice = action;
    confirmation.error = "";
    return true;
  }

  selectedChoice() {
    const confirmation = this.confirmation;
    if (!confirmation?.plan) return null;
    return confirmation.plan.choices.find((c) => c.action === confirmation.choice) ?? null;
  }

  closeRemove() {
    if (this.confirmation?.busy) return false;
    this.confirms++;
    this.confirmation = null;
    return true;
  }

  // A read already running may have missed a result; wait for it, then refresh after the action.
  async reload() {
    await this.reading;
    await this.read();
  }

  async confirmRemove() {
    const current = this.confirmation;
    const selected = this.selectedChoice();
    if (!current || !selected || !selected.runnable || current.busy) return false;
    current.busy = true;
    current.error = "";
    const args = ["remove", current.entry.remove_id, "--host", current.entry.host, "--action", selected.action];
    if (selected.confirm) args.push("--confirm", selected.confirm);
    let result;
    try {
      result = await this.run(args);
    } catch (e) {
      result = { code: 1, stdout: "", stderr: String(e.message ?? e) };
    }
    if (this.confirmation !== current) return false;
    current.busy = false;
    const lines = `${result.stderr ?? ""}\n${result.stdout ?? ""}`.trim().split("\n").filter(Boolean);
    if (result.code === 0) {
      const output = String(result.stdout ?? "").trim().split("\n").filter(Boolean);
      this.confirmation = null;
      this.confirms++;
      this.notice = { title: `${selected.label}: ${current.entry.name}`, lines: output.length ? output : [selected.label] };
      await this.reload();
      return true;
    }
    current.error = lines.join("\n") || `fovea remove failed (${result.code})`;
    this.notice = { title: current.entry.name, lines: lines.length ? lines : [current.error] };
    // Facts changed under a drop: show the fresh summary and its new digest instead.
    if (selected.action === "drop") {
      await this.loadPlan(this.confirms, current.entry, "drop");
      if (this.confirmation) this.confirmation.error = current.error;
    }
    return false;
  }

  async unhide(entry) {
    let result;
    try {
      result = await this.run(["remove", entry.remove_id, "--host", entry.host, "--action", "unhide"]);
    } catch (e) {
      result = { code: 1, stdout: "", stderr: String(e.message ?? e) };
    }
    const lines = `${result.stderr ?? ""}\n${result.stdout ?? ""}`.trim().split("\n").filter(Boolean);
    if (result.code === 0) {
      const output = String(result.stdout ?? "").trim().split("\n").filter(Boolean);
      this.notice = { title: entry.name, lines: output.length ? output : ["unhidden"] };
      await this.reload();
      return true;
    }
    this.notice = { title: entry.name, lines: lines.length ? lines : [`fovea remove failed (${result.code})`] };
    return false;
  }
}
