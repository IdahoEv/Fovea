// The Fovea Triage List in herdr. `fovea panel` decides rows, order and text, `triage-panel.js` keeps the
// state, and this draws it. It changes no work and no records.
import { View, div, image, svg } from "gpui-kit";
import { h_flex, TextView, v_flex } from "gpui-base";
import { checking, exec, panes, props, run, settings, theme, window as appWindow } from "herdr";
import { detailHtml, tagChars, TriagePanel } from "./triage-panel.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;
const COLUMN_GAP = 6;
const TEXT_SIZE = 13;
// Monospace, so the tags column can be sized from its character count.
const TAG_FONT = "JetBrains Mono";
const TAG_CHAR_WIDTH = TEXT_SIZE * 0.6;
// Narrower than this, the sidebar has folded to a rail.
const RAIL_WIDTH = 160;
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

// A terminal without a pane, such as a sub-agent, can only be peeked at.
function front({ terminal, argv, folder, name }) {
  if (argv) {
    run("terminal.open", { argv, name, ...(folder ? { folder } : {}) });
    return;
  }
  const pane = panes().find((p) => p.terminal === terminal);
  if (pane) run("pane.focus", { pane: pane.pane });
  else run("terminal.peek", { terminal });
}

export default class Triage extends View {
  init(_props, cx) {
    this.panel = new TriagePanel((args) => exec("fovea", args, { timeout: 60000 }));
    this.expanded = new Set();
    this.showDetail = false;
    if (checking()) return;
    this.keep(cx, READ_MS, () => this.panel.read());
    this.keep(cx, REFRESH_MS, () => this.panel.refresh());
  }

  // Runs `update` now and on every tick while the window can be seen.
  keep(cx, ms, update) {
    const tick = (cx) =>
      cx.spawn(async (cx) => {
        if (await update()) cx.notify();
      });
    cx.timer.every(ms, (cx) => {
      if (appWindow()?.visible !== false) tick(cx);
    });
    tick(cx);
  }

  jump(entry, cx) {
    cx.spawn(async (cx) => {
      const target = await this.panel.jump(entry);
      if (target === null) return;
      if (target.terminal || target.argv) front(target);
      cx.notify();
    });
  }

  show(entry, cx) {
    cx.spawn(async (cx) => {
      if (await this.panel.show(entry)) cx.notify();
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
      .child(div().w(this.tagsWidth).flex_none().truncate().font_family(TAG_FONT).text_color(color).child(entry.tags ?? ""))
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
        el.child(div().pl(12 + 16 + 16 + this.tagsWidth + COLUMN_GAP * 4).truncate().text_size(11).text_color(entry.needs_you ? t.blocked : t.muted).child(detail)),
      );
    return [row, ...shown.flatMap((h) => this.entry(t, h, depth + 1, id))];
  }

  toolbar(t) {
    const { group, project, host } = this.panel.filter;
    const choice = (name, value) =>
      this.button(t, name, `${name}: ${value}`, (cx) => {
        this.panel.cycle(name);
        cx.notify();
      });
    return h_flex()
      .flex_wrap()
      .gap(4)
      .px(8)
      .py(4)
      .text_size(11)
      .child(choice("group", group || "none"))
      .child(choice("project", project || "all"))
      .child(choice("host", host || "all"))
      .child(
        this.button(t, "detail", `detail: ${this.showDetail ? "on" : "off"}`, (cx) => {
          this.showDetail = !this.showDetail;
          cx.notify();
        }),
      );
  }

  body(t) {
    const { data, error } = this.panel;
    const muted = (text) => [div().px(8).text_color(t.muted).child(text)];
    if (!data) return error ? [] : muted("Reading…");
    const sections = this.panel.sections();
    this.tagsWidth = Math.ceil(tagChars(sections) * TAG_CHAR_WIDTH);
    if (!sections.length) return muted("Nothing open.");
    return sections.flatMap((section, i) => [
      ...(section.title
        ? [div().px(8).pt(8).text_size(11).text_color(t.dim).child(`${section.title} (${section.entries.length})`)]
        : []),
      ...section.entries.flatMap((e) => this.entry(t, e, 0, `s${i}`)),
    ]);
  }

  render() {
    const t = theme();
    const bare = props()?.bare === true;
    const root = v_flex()
      .id("root")
      .size_full()
      .when(!bare, (el) => el.bg(t.surface))
      .text_size(TEXT_SIZE)
      .text_color(t.foreground)
      .on_size_change((size, cx) => {
        const rail = size.width / (settings().zoom ?? 1) < RAIL_WIDTH;
        if (rail === this.rail) return;
        this.rail = rail;
        cx.notify();
      });
    if (this.rail) return root;
    const { detail, notice } = this.panel;
    const error = this.panel.error || this.panel.refreshError;
    if (detail !== null) {
      return root
        .child(
          h_flex().px(8).py(4).child(
            this.button(t, "back", "← list", (cx) => {
              this.panel.closeDetail();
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
            .text_size(13)
            .text_color(t.foreground)
            .child(TextView.html("detail-text", detailHtml(detail)).selectable(true)),
        );
    }
    return root
      .child(this.toolbar(t))
      .children(error ? [div().px(8).py(4).text_color(t.blocked).child(error)] : [])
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
                  this.panel.notice = null;
                  cx.notify();
                })
                .child(div().font_semibold().child(`${notice.title} (click to close)`))
                .children(notice.lines.map((line) => div().child(line))),
            ]
          : [],
      );
  }
}
