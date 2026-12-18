// The Fovea Triage List. `fovea panel` decides rows, order and text; this draws them and asks
// `fovea jump` and `fovea show` when you pick one. It changes no work and no records.
import { View, div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, exec, panes, run, theme, window as appWindow } from "herdr";

const GROUPS = ["", "project", "host"];
const REFRESH_MS = 10000;
const COLUMN_GAP = 6;
const NAME_OFFSET = 12 + 16 + 16 + 72 + 110 + COLUMN_GAP * 5;
const AGENT_ICONS = {
  claude: { icon: "icons/claude.svg", tint: false },
  codex: { icon: "icons/codex.svg", tint: false },
  opencode: { icon: "icons/opencode.svg", tint: true },
  agy: { icon: "icons/antigravity.svg", tint: false },
};
const GLYPH_ICONS = {
  workstream: "mods/fovea/glyph-workstream.svg",
  standalone: "mods/fovea/glyph-standalone.svg",
  helper: "mods/fovea/glyph-helper.svg",
  worktree: "mods/fovea/glyph-worktree.svg",
};

function agentIcon(entry, size, color) {
  const name = String(entry.tool || entry.agent || "").replace(/\?$/, "");
  const program = AGENT_ICONS[name];
  if (!program?.icon) return null;
  return program.tint
    ? svg(program.icon).size(size).flex_none().text_color(color)
    : image(program.icon).w(size).h(size).flex_none();
}

async function fovea(args) {
  const result = await exec("fovea", args, { timeout: 60000 });
  if (result.code !== 0) throw new Error(result.stderr.trim() || `fovea ${args[0]} failed`);
  return result.stdout;
}

const next = (values, current) => values[(values.indexOf(current) + 1) % values.length];

// A terminal without a pane, such as a sub-agent, can only be peeked at.
function open(terminal) {
  const pane = panes().find((p) => p.terminal === terminal);
  if (pane) run("pane.focus", { pane: pane.pane });
  else run("terminal.peek", { terminal });
}

export default class Triage extends View {
  init(_props, cx) {
    this.data = null;
    this.error = "";
    this.notice = null;
    this.detail = null;
    this.expanded = new Set();
    this.showDetail = false;
    this.filter = { group: "", project: "", host: "" };
    this.busy = false;
    this.again = false;
    this.jumps = 0;
    this.shows = 0;
    if (checking()) return;
    cx.timer.every(REFRESH_MS, (cx) => {
      if (appWindow()?.visible !== false) this.refresh(cx);
    });
    this.refresh(cx);
  }

  refresh(cx) {
    if (this.busy) {
      this.again = true;
      return;
    }
    this.busy = true;
    cx.spawn(async (cx) => {
      const { group, project, host } = this.filter;
      const args = ["panel"];
      if (group) args.push("--group-by", group);
      if (project) args.push("--project", project);
      if (host) args.push("--host", host);
      try {
        this.data = JSON.parse(await fovea(args));
        this.error = "";
      } catch (e) {
        this.error = String(e.message ?? e);
        this.data = null;
      }
      this.busy = false;
      cx.notify();
      if (this.again) {
        this.again = false;
        this.refresh(cx);
      }
    });
  }

  setFilter(name, values, cx) {
    this.filter[name] = next(values, this.filter[name]);
    this.refresh(cx);
    cx.notify();
  }

  jump(entry, cx) {
    if (!entry.session_id) {
      this.notice = { title: entry.name, lines: ["no session to jump to"] };
      return cx.notify();
    }
    // A remote check is slow; an earlier click must not take focus from a later one.
    const asked = ++this.jumps;
    cx.spawn(async (cx) => {
      try {
        const target = JSON.parse(await fovea(["jump", entry.session_id, "--host", entry.host, "--json"]));
        if (asked !== this.jumps) return;
        if (target.terminal) {
          this.notice = null;
          open(target.terminal);
        } else {
          const lines = [target.reason, target.warning, target.command].filter(Boolean);
          this.notice = { title: entry.name, lines };
        }
      } catch (e) {
        if (asked !== this.jumps) return;
        this.notice = { title: entry.name, lines: [String(e.message ?? e)] };
      }
      cx.notify();
    });
  }

  show(entry, cx) {
    const asked = ++this.shows;
    cx.spawn(async (cx) => {
      let detail;
      try {
        detail = await fovea(["show", entry.detail_id, "--host", entry.host]);
      } catch (e) {
        detail = String(e.message ?? e);
      }
      if (asked !== this.shows) return;
      this.detail = detail;
      cx.notify();
    });
  }

  button(t, id, label, onClick) {
    return div()
      .id(id)
      .px(6)
      .rounded(4)
      .text_color(t.muted)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover).text_color(t.foreground))
      .on_click((_e, cx) => {
        cx.stop_propagation();
        onClick(cx);
      })
      .child(label);
  }

  statusGlyph(t, state) {
    if (state === "working") return svg("mods/workspace-chrome/spinner.svg").size(12).mx(1).flex_none().text_color(t.working).spin(900);
    if (state === "waiting" || state === "blocked") return div().size(14).flex_none().rounded(4).bg(t.blocked + "26").text_size(10.5).font_bold().text_color(t.blocked).flex().items_center().justify_center().child("!");
    if (state === "idle") return div().size(7).mx(3).flex_none().rounded(4).border(1.5).border_color(t.idle ?? t.dim);
    if (state === "ended" || state === "done") return div().size(7).mx(3).flex_none().rounded(4).bg(t.done ?? t.dim);
    return div().size(7).mx(3).flex_none().rounded(4).bg(t.dim + "00");
  }

  entry(t, entry, depth, path) {
    const helpers = entry.helpers ?? [];
    const open = this.expanded.has(entry.key);
    const shown = helpers.filter((h) => open || h.always_shown);
    const color = entry.needs_you ? t.blocked : entry.stale || entry.done ? t.dim : t.foreground;
    const id = `${path}:${entry.key}`;
    const pic = agentIcon(entry, 16, t.foreground);
    const glyphIcon = GLYPH_ICONS[entry.kind];
    const head = h_flex()
      .gap(COLUMN_GAP)
      .items_center()
      .child(div().w(12).flex_none().text_center().font_semibold().text_color(t.blocked).child(entry.attention ? "!" : ""))
      .child(
        div()
          .size(16)
          .flex_none()
          .flex()
          .items_center()
          .justify_center()
          .when(Boolean(glyphIcon), (el) => el.child(svg(glyphIcon).size(16).flex_none().text_color(color)))
          .when(!glyphIcon, (el) => el.child(div().text_color(color).text_center().child(entry.glyph))),
      )
      .child(
        div()
          .size(16)
          .flex_none()
          .flex()
          .items_center()
          .justify_center()
          .when(Boolean(pic), (el) => el.child(pic)),
      )
      .child(div().w(72).flex_none().truncate().text_color(color).child(entry.label ?? ""))
      .child(div().w(110).flex_none().truncate().text_color(color).child(entry.tags ?? ""))
      .child(div().flex_1().min_w(0).truncate().font_semibold().text_color(color).child(entry.name ?? ""))
      .children(
        helpers.length
          ? [
              this.button(t, `x-${id}`, `${open ? "▾" : "▸"}${helpers.length}`, (cx) => {
                if (open) this.expanded.delete(entry.key);
                else this.expanded.add(entry.key);
                cx.notify();
              }),
            ]
          : [],
      )
      .child(div().w(36).flex_none().text_right().text_size(11).text_color(t.dim).child(entry.last_seen ?? ""))
      .child(
        div()
          .size(16)
          .flex_none()
          .flex()
          .items_center()
          .justify_center()
          .when(Boolean(entry.status), (el) => el.tooltip(entry.status))
          .child(this.statusGlyph(t, entry.state)),
      )
      .children(entry.detail_id ? [this.button(t, `d-${id}`, "ⓘ", (cx) => this.show(entry, cx))] : []);
    const detail = entry.detail ?? "";
    const row = v_flex()
      .id(`e-${id}`)
      .pl(8 + depth * 16)
      .pr(8)
      .py(3)
      .rounded(5)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => this.jump(entry, cx))
      .child(head)
      .when(this.showDetail && Boolean(detail), (el) =>
        el.child(div().pl(NAME_OFFSET).truncate().text_size(11).text_color(entry.needs_you ? t.blocked : t.muted).child(detail)),
      );
    return [row, ...shown.flatMap((h) => this.entry(t, h, depth + 1, id))];
  }

  toolbar(t) {
    const { group, project, host } = this.filter;
    return h_flex()
      .gap(4)
      .px(8)
      .py(4)
      .text_size(11)
      .child(this.button(t, "group", `group: ${group || "none"}`, (cx) => this.setFilter("group", GROUPS, cx)))
      .child(
        this.button(t, "project", `project: ${project || "all"}`, (cx) =>
          this.setFilter("project", ["", ...(this.data?.projects ?? [])], cx),
        ),
      )
      .child(
        this.button(t, "host", `host: ${host || "all"}`, (cx) =>
          this.setFilter("host", ["", ...(this.data?.hosts ?? [])], cx),
        ),
      )
      .child(
        this.button(t, "detail", `detail: ${this.showDetail ? "on" : "off"}`, (cx) => {
          this.showDetail = !this.showDetail;
          cx.notify();
        }),
      );
  }

  body(t) {
    if (this.error) return [div().px(8).text_color(t.blocked).child(this.error)];
    if (!this.data) return [div().px(8).text_color(t.muted).child("Reading…")];
    const sections = this.data.sections;
    if (!sections.length) return [div().px(8).text_color(t.muted).child("Nothing open.")];
    return sections.flatMap((section, i) => [
      ...(section.title
        ? [div().px(8).pt(8).text_size(11).text_color(t.dim).child(`${section.title} (${section.entries.length})`)]
        : []),
      ...section.entries.flatMap((e) => this.entry(t, e, 0, `s${i}`)),
    ]);
  }

  render() {
    const t = theme();
    const root = v_flex().size_full().bg(t.surface).text_size(13).text_color(t.foreground);
    if (this.detail !== null) {
      return root
        .child(
          h_flex().px(8).py(4).child(
            this.button(t, "back", "← list", (cx) => {
              this.shows++;
              this.detail = null;
              cx.notify();
            }),
          ),
        )
        .child(
          v_flex()
            .id("detail")
            .flex_1()
            .min_h(0)
            .overflow_y_scroll()
            .px(8)
            .text_size(12)
            .children(this.detail.split("\n").map((line) => div().child(line || " "))),
        );
    }
    const notice = this.notice;
    return root
      .child(this.toolbar(t))
      .child(v_flex().id("list").flex_1().min_h(0).overflow_y_scroll().px(4).children(this.body(t)))
      .children(
        notice
          ? [
              v_flex()
                .id("notice")
                .px(8)
                .py(6)
                .border_t_1()
                .border_color(t.border)
                .text_size(11)
                .on_click((_e, cx) => {
                  this.notice = null;
                  cx.notify();
                })
                .child(div().font_semibold().child(`${notice.title} (click to close)`))
                .children(notice.lines.map((line) => div().child(line))),
            ]
          : [],
      );
  }
}
