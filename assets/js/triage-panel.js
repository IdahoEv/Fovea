// State of a Triage List panel, for any UI: the last good read, the filter, and which request is current.
// `read` is the fast local loop and `refresh` the slow network one; the UI only decides when each ticks.
// The UI supplies `run(args)`, resolving to { code, stdout, stderr } of one `fovea` command.

export const GROUPS = ["", "project", "host", "agent", "kind"];

// A command the host never settles must not stop every later one.
// Both outlast the UI's own command timeout, so a command that is only slow still lands.
const READ_DEADLINE_MS = 65_000;
const REFRESH_DEADLINE_MS = 90_000;

const next = (values, current) => values[(values.indexOf(current) + 1) % values.length];

function groupTitle(entry, group) {
  if (!group) return "";
  const raw = String(entry[group === "host" ? "host_name" : group] ?? "");
  const value = group === "agent" ? raw.replace(/\?$/, "") : raw;
  return value || `(no ${group})`;
}

export const PARKED_KEY = "section:parked";

// Mirrors `fovea panel --group-by --project --host`, so a click needs no new read.
export function sectionsOf(data, { group = "", project = "", host = "" } = {}) {
  const matches = (entry) => (!project || entry.project === project) && (!host || entry.host === host);
  const groups = new Map();
  const stale = [];
  const parked = [];
  for (const entry of data.sections.flatMap((section) => section.entries).filter(matches)) {
    if (entry.parked && !entry.stale) {
      parked.push(entry);
      continue;
    }
    if (entry.stale) {
      stale.push(entry);
      continue;
    }
    const title = groupTitle(entry, group);
    if (!groups.has(title)) groups.set(title, []);
    groups.get(title).push(entry);
  }
  const sections = [...groups].map(([title, entries]) => ({ title, stale: false, entries }));
  if (stale.length) sections.push({ title: "Stale", stale: true, entries: stale });
  if (parked.length) sections.push({ title: "Parked", stale: false, parked: true, entries: parked });
  return sections;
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
  for (const { title, entries, parked } of sections) {
    if (parked) {
      // The closed section's title is itself a row, so the keyboard can reach and open it.
      rows.push({ entry: { key: PARKED_KEY, section: true }, child: child++ });
      if (expanded.has(PARKED_KEY)) entries.forEach(add);
      continue;
    }
    if (title) child++;
    entries.forEach(add);
  }
  return rows;
}

// In characters: each row lays out alone, so a shared column needs its width worked out here.
export function tagChars(sections) {
  const widest = (entries) =>
    entries.reduce((most, e) => Math.max(most, [...(e.tags ?? "")].length, widest(e.helpers ?? [])), 0);
  return widest(sections.flatMap((section) => section.entries));
}

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;" };
const escape = (value) => value.replace(/[&<>]/g, (c) => ESCAPES[c]);

// A workstream's own alert names no session, so the workstream is what tells two apart.
export const alertKey = (alert) => (alert ? `${alert.host}:${alert.session_id}:${alert.detail_id}` : "");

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
  constructor(run, now = Date.now) {
    this.run = run;
    this.now = now;
    this.data = null;
    this.error = "";
    this.refreshError = "";
    this.notice = null;
    this.detail = null;
    this.filter = { group: "", project: "", host: "" };
    this.hostLabel = "";
    this.reading = null;
    this.readDeadline = 0;
    this.abandonRead = null;
    this.reads = 0;
    this.refreshDeadline = 0;
    this.refreshes = 0;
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
    if (this.reading && this.now() < this.readDeadline) return false;
    const releaseStuck = this.abandonRead;
    const asked = ++this.reads;
    this.readDeadline = this.now() + READ_DEADLINE_MS;
    this.reading = Promise.race([this.load(asked), new Promise((resolve) => (this.abandonRead = resolve))]);
    releaseStuck?.();
    await this.reading;
    if (asked === this.reads) this.reading = null;
    return true;
  }

  async load(asked) {
    let data;
    let error = "";
    try {
      data = JSON.parse(await this.fovea(this.panelArgs()));
    } catch (e) {
      error = String(e.message ?? e);
    }
    if (asked !== this.reads) return;
    this.data = data ?? this.data;
    this.error = error;
    this.rememberHost();
  }

  async toggleShowHidden() {
    this.showHidden = !this.showHidden;
    await this.reading;
    await this.read();
    return true;
  }

  // False when another refresh is still running.
  async refresh() {
    if (this.now() < this.refreshDeadline) return false;
    const asked = ++this.refreshes;
    this.refreshDeadline = this.now() + REFRESH_DEADLINE_MS;
    const error = await this.refreshDue();
    if (asked !== this.refreshes) return false;
    this.refreshError = error;
    // A read that started before the refresh ended may have missed its results.
    await this.reading;
    await this.read();
    if (asked === this.refreshes) this.refreshDeadline = 0;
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
    const choices = this.data?.[`${name}s`] ?? [];
    // Hosts are chosen by ID, because a host's name can change between reads.
    const values = name === "group" ? GROUPS : ["", ...(name === "host" ? choices.map((h) => h.id) : choices)];
    this.filter[name] = next(values, this.filter[name]);
    this.rememberHost();
  }

  // A filtered host with no rows left drops out of the list but still needs its name.
  rememberHost() {
    this.hostLabel = this.data?.hosts.find((h) => h.id === this.filter.host)?.name ?? this.hostLabel;
  }

  hostName() {
    return this.filter.host && this.hostLabel;
  }

  // `{terminal}` to focus, `{argv, folder, machine?, name, space}` to open, `{}` with a notice to read, or null when a later
  // click took over.
  jump(entry) {
    return this.reach(entry, false);
  }

  // As `jump`, but a stopped session is resumed in a new tab.
  resume(entry) {
    return this.reach(entry, true);
  }

  async reach(entry, resume) {
    // A remote check is slow; an earlier click must not take focus from a later one.
    const asked = ++this.jumps;
    const note = (lines, extra = {}) => {
      this.notice = { title: entry.name, lines, ...extra };
      return {};
    };
    const id = entry.session_id || (entry.detail_id?.startsWith("ws-") ? entry.detail_id : "");
    if (!id) return note(["no session to jump to"]);
    try {
      const target = JSON.parse(await this.fovea(["jump", id, "--host", entry.host, "--json"]));
      if (asked !== this.jumps) return null;
      const { terminal, argv, folder, machine, resumable } = target;
      const space = ["Fovea", entry.project?.split("/").pop()].filter(Boolean).join(" ");
      if (terminal || argv?.length) {
        this.notice = null;
        if (terminal) return { terminal };
        return { argv, folder, ...(machine ? { machine } : {}), name: entry.name, space };
      }
      if (resume && resumable) {
        this.notice = null;
        return { argv: ["fovea", "resume", id, "--host", entry.host, "--hold"], name: entry.name, space };
      }
      return note([target.reason, target.warning, target.command].filter(Boolean), resumable ? { resume: entry } : {});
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
    const confirm = selected.confirm ? ["--confirm", selected.confirm] : [];
    const result = await this.remove(current.entry, selected.action, ...confirm);
    if (this.confirmation !== current) return false;
    current.busy = false;
    if (result.ok) {
      this.confirmation = null;
      this.confirms++;
      this.notice = { title: `${selected.label}: ${current.entry.name}`, lines: result.output.length ? result.output : [selected.label] };
      await this.reload();
      return true;
    }
    current.error = result.lines.join("\n");
    this.notice = { title: current.entry.name, lines: result.lines };
    // Facts changed under a drop: show the fresh summary and its new digest instead.
    if (selected.action === "drop") {
      await this.loadPlan(this.confirms, current.entry, "drop");
      if (this.confirmation) this.confirmation.error = current.error;
    }
    return false;
  }

  // One `fovea remove` action: its stdout lines, and every line it printed for when it failed.
  async remove(entry, action, ...extra) {
    let result;
    try {
      result = await this.run(["remove", entry.remove_id, "--host", entry.host, "--action", action, ...extra]);
    } catch (e) {
      result = { code: 1, stdout: "", stderr: String(e.message ?? e) };
    }
    const split = (text) => text.trim().split("\n").filter(Boolean);
    const lines = split(`${result.stderr ?? ""}\n${result.stdout ?? ""}`);
    return {
      ok: result.code === 0,
      output: split(String(result.stdout ?? "")),
      lines: lines.length ? lines : [`fovea remove failed (${result.code})`],
    };
  }

  async togglePark(entry) {
    const action = entry.parked ? "unpark" : "park";
    let result;
    try {
      result = await this.run([action, entry.park_id, "--host", entry.host]);
    } catch (e) {
      result = { code: 1, stdout: "", stderr: String(e.message ?? e) };
    }
    if (result.code !== 0) {
      const lines = String(result.stderr || result.stdout || `fovea ${action} failed`).trim().split("\n");
      this.notice = { title: entry.name, lines };
      return false;
    }
    await this.reload();
    return true;
  }

  async unhide(entry) {
    const result = await this.remove(entry, "unhide");
    if (!result.ok) {
      this.notice = { title: entry.name, lines: result.lines };
      return false;
    }
    this.notice = { title: entry.name, lines: result.output.length ? result.output : ["unhidden"] };
    await this.reload();
    return true;
  }
}
