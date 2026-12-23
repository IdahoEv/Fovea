// The Fovea Triage List in herdr. `fovea panel` decides rows, order and text, `triage-panel.js` keeps the
// state, and this draws it. Rows can be hidden; the × writes only through `fovea remove`.
import { View, div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, exec, panes, run, theme, window as appWindow } from "herdr";
import { TriagePanel } from "./triage-panel.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;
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

// A terminal without a pane, such as a sub-agent, can only be peeked at.
function open(terminal) {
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
      const terminal = await this.panel.jump(entry);
      if (terminal === null) return;
      if (terminal) open(terminal);
      cx.notify();
    });
  }

  show(entry, cx) {
    cx.spawn(async (cx) => {
      if (await this.panel.show(entry)) cx.notify();
    });
  }

  openRemove(entry, cx) {
    cx.spawn(async (cx) => {
      await this.panel.openRemove(entry);
      cx.notify();
    });
  }

  unhide(entry, cx) {
    cx.spawn(async (cx) => {
      await this.panel.unhide(entry);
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

  removeButton(t, id, onClick) {
    return div()
      .id(id)
      .px(4)
      .rounded(4)
      .text_color(t.dim)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover).text_color(t.blocked))
      .on_click((_e, cx) => {
        cx.stop_propagation();
        onClick(cx);
      })
      .child("×");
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
    const color = entry.needs_you ? t.blocked : entry.stale || entry.done || entry.hidden ? t.dim : t.foreground;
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
      .children(
        entry.hidden
          ? [this.button(t, `un-${id}`, "unhide", (cx) => this.unhide(entry, cx))]
          : [],
      )
      .children(entry.detail_id ? [this.button(t, `d-${id}`, "ⓘ", (cx) => this.show(entry, cx))] : [])
      .children(entry.remove_id ? [this.removeButton(t, `rm-${id}`, (cx) => this.openRemove(entry, cx))] : []);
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
    const { group, project, host } = this.panel.filter;
    const choice = (name, value) =>
      this.button(t, name, `${name}: ${value}`, (cx) => {
        this.panel.cycle(name);
        cx.notify();
      });
    return h_flex()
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
      )
      .child(
        this.button(t, "hidden", `show hidden: ${this.panel.showHidden ? "on" : "off"}`, (cx) => {
          cx.spawn(async (cx) => {
            await this.panel.toggleShowHidden();
            cx.notify();
          });
        }),
      );
  }

  removeHeader(t) {
    const { entry } = this.panel.confirmation;
    return h_flex()
      .px(8)
      .py(4)
      .gap(6)
      .items_center()
      .child(
        this.button(t, "rm-back", "← list", (cx) => {
          this.panel.closeRemove();
          cx.notify();
        }),
      )
      .child(div().font_semibold().child(entry.name ?? ""));
  }

  removeBody(t) {
    const confirmation = this.panel.confirmation;
    const plan = confirmation.plan;
    const body = v_flex().id("remove").flex_1().min_h(0).overflow_y_scroll().px(10).py(6).gap(6).text_size(12);
    if (!plan) {
      return body.child(div().text_color(t.blocked).child(confirmation.error || "Reading…"));
    }
    const selected = this.panel.selectedChoice();
    body.child(
      h_flex().gap(6).items_center().children(
        plan.choices.map((option) => {
          if (!option.runnable) {
            const warnings = (option.warnings ?? []).join(" ");
            const text = warnings ? `${option.label}: ${warnings}` : option.label;
            return div().px(6).py(3).rounded(4).text_color(t.dim).child(text);
          }
          const active = selected?.action === option.action;
          return div()
            .id(`rm-choice-${option.action}`)
            .px(8)
            .py(3)
            .rounded(4)
            .cursor_pointer()
            .text_color(active ? t.foreground : t.muted)
            .when(active, (el) => el.bg(t.hover).font_semibold())
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_click((_e, cx) => {
              this.panel.selectChoice(option.action);
              cx.notify();
            })
            .child(option.label);
        }),
      ),
    );
    for (const option of plan.choices.filter((c) => !c.runnable && c.command)) {
      body.child(div().text_color(t.muted).child(`${option.summary} ${option.command}`));
    }
    if (confirmation.error) {
      body.children(
        confirmation.error.split("\n").map((line) => div().text_color(t.blocked).child(line)),
      );
    }
    if (selected) {
      body.children((selected.warnings ?? []).map((line) => div().text_color(t.blocked).child(line)));
      if (selected.summary) {
        body.child(
          v_flex()
            .gap(1)
            .border_t_1()
            .border_color(t.border)
            .pt(4)
            .children(selected.summary.split("\n").map((line) => div().child(line || " "))),
        );
      }
    }
    const actions = h_flex().gap(6).items_center();
    if (selected?.runnable) {
      actions.child(
        div()
          .id("rm-confirm")
          .px(10)
          .py(4)
          .rounded(4)
          .cursor_pointer()
          .bg(t.hover)
          .font_semibold()
          .text_color(t.foreground)
          .hover((s) => s.bg(t.blocked).text_color(t.foreground))
          .on_click((_e, cx) => {
            cx.spawn(async (cx) => {
              await this.panel.confirmRemove();
              cx.notify();
            });
          })
          .child(confirmation.busy ? "Working…" : `Confirm ${selected.label}`),
      );
    }
    actions.child(
      this.button(t, "rm-cancel", "Cancel", (cx) => {
        this.panel.closeRemove();
        cx.notify();
      }),
    );
    return body.child(actions);
  }

  body(t) {
    const { data, error } = this.panel;
    const muted = (text) => [div().px(8).text_color(t.muted).child(text)];
    if (!data) return error ? [] : muted("Reading…");
    const sections = this.panel.sections();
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
    const root = v_flex().size_full().bg(t.surface).text_size(13).text_color(t.foreground);
    const { detail, notice } = this.panel;
    const error = this.panel.error || this.panel.refreshError;
    if (this.panel.confirmation !== null) {
      return root.child(this.removeHeader(t)).child(this.removeBody(t));
    }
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
            .text_size(12)
            .children(detail.split("\n").map((line) => div().child(line || " "))),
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
