// The Fovea Triage List in herdr. `fovea panel` decides rows, order and text, `triage-panel.js` keeps the
// state, and this draws it. Rows can be hidden; the × writes only through `fovea remove`.
import { View, div, image, svg } from "gpui-kit";
import { h_flex, ScrollHandle, TextView, v_flex } from "gpui-base";
import { checking, exec, focused, nextCommand, panes, props, run, settings, spaces, theme, window as appWindow } from "herdr";
import { detailHtml, listAction, shownHelpers, startKey, stepKey, tagChars, TriagePanel, visibleRows } from "./triage-panel.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;
const FOCUS_MS = 250;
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

// A new tab in this computer's space of that name, made with it if there is none.
function openTab({ argv, folder, name, space }) {
  const tab = { argv, ...(folder ? { folder } : {}) };
  const found = spaces().find((s) => s.name === space && !s.machine);
  if (found) run("tab.new", { space: found.id, name, ...tab });
  else run("space.new", { name: space, tab: name, machine: "", ...tab });
}

// A terminal without a pane, such as a sub-agent, can only be peeked at.
function front(target) {
  if (target.argv) return openTab(target);
  const { terminal } = target;
  const pane = panes().find((p) => p.terminal === terminal);
  if (pane) run("pane.focus", { pane: pane.pane });
  else run("terminal.peek", { terminal });
}

export default class Triage extends View {
  init(_props, cx) {
    this.panel = new TriagePanel((args) => exec("fovea", args, { timeout: 60000 }));
    this.expanded = new Set();
    this.showDetail = false;
    this.peeked = new Set();
    this.cursor = "";
    this.handle = cx.focus_handle();
    this.scroll = ScrollHandle.new();
    if (checking()) return;
    cx.spawn(async (cx) => {
      for (;;) {
        const command = await nextCommand();
        if (command === "list") this.enterList();
        cx.notify();
      }
    });
    // Clicking back into the same terminal redraws nothing, so list mode would look left on.
    cx.timer.every(FOCUS_MS, (cx) => {
      if (this.listMode && !this.handle.is_focused()) cx.notify();
    });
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

  rows() {
    return visibleRows(this.panel.sections(), this.expanded);
  }

  // Takes the keyboard, remembering the pane to hand it back to.
  enterList() {
    if (this.rail) return;
    const now = focused();
    if (now?.pane) this.from = now.pane;
    this.panel.closeDetail();
    this.panel.closeRemove();
    this.cursor = startKey(this.rows(), now?.terminal, this.cursor);
    this.reveal();
    this.listMode = true;
    this.handle.focus();
  }

  reveal() {
    const row = this.rows().find(({ entry }) => entry.key === this.cursor);
    if (row) this.scroll.scroll_to_item(row.child);
  }

  leaveList() {
    if (!this.from) return;
    this.listMode = false;
    run("pane.focus", { pane: this.from });
  }

  press(keystroke, cx) {
    const action = listAction(keystroke);
    if (!action) return;
    cx.stop_propagation();
    // The dialog and the detail cover the list, so only Esc acts there.
    if (this.panel.confirmation !== null || this.panel.detailOpen()) {
      if (action === "leave") {
        if (this.panel.confirmation !== null) this.panel.closeRemove();
        else this.panel.closeDetail();
        this.reveal();
      }
      cx.notify();
      return;
    }
    const rows = this.rows();
    const entry = rows.find((r) => r.entry.key === this.cursor)?.entry;
    if (action === "up" || action === "down") {
      this.cursor = stepKey(rows, this.cursor, action === "up" ? -1 : 1);
      this.reveal();
    } else if (action === "leave") this.leaveList();
    else if (entry && action === "open") this.jump(entry, cx);
    else if (action === "remove") {
      if (entry?.remove_id) this.openRemove(entry, cx);
    } else if (action === "detail") {
      if (entry?.detail_id) this.show(entry, cx);
    } else if (entry) {
      for (const set of [this.peeked, this.expanded]) {
        if (action === "more") set.add(entry.key);
        else set.delete(entry.key);
      }
    }
    cx.notify();
  }

  jump(entry, cx) {
    cx.spawn(async (cx) => {
      const target = await this.panel.jump(entry);
      if (target === null) return;
      if (target.terminal || target.argv) {
        this.listMode = false;
        front(target);
      }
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
    const shown = shownHelpers(entry, this.expanded);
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
      .child(div().flex_none().text_size(11).text_color(t.dim).child(entry.last_seen ?? ""))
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
      // The sidebar has no room for these; list mode's `i` and `x` do the same.
      .children(!this.bare && entry.detail_id ? [this.button(t, `d-${id}`, "ⓘ", (cx) => this.show(entry, cx))] : [])
      .children(!this.bare && entry.remove_id ? [this.removeButton(t, `rm-${id}`, (cx) => this.openRemove(entry, cx))] : []);
    const detail = entry.detail ?? "";
    const row = v_flex()
      .id(`e-${id}`)
      .pl(8 + depth * 16)
      .pr(8)
      .py(3)
      .rounded(5)
      .border(1)
      .border_color(this.listing && this.cursor === entry.key ? t.accent : t.dim + "00")
      .cursor_pointer()
      .hover((s) => s.bg(t.hover))
      .when(Boolean(entry.terminal) && entry.terminal === this.current, (el) => el.bg(t.selected))
      .on_click((_e, cx) => this.jump(entry, cx))
      .child(head)
      .when((this.showDetail || this.peeked.has(entry.key)) && Boolean(detail), (el) =>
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
    this.listing = this.listMode && this.handle.is_focused();
    // Selecting text in the detail moves focus inside the mod, where Esc must still work.
    if (!this.listing && this.panel.detail === null && this.panel.confirmation === null) this.listMode = false;
    this.current = focused()?.terminal;
    this.bare = props()?.bare === true;
    const root = v_flex()
      .id("root")
      // Focusable only in list mode, so a click never takes the keyboard from the terminal.
      .when(this.listMode, (el) => el.track_focus(this.handle).on_key_down((e, cx) => this.press(e.keystroke, cx)))
      .size_full()
      .when(!this.bare, (el) => el.bg(t.surface))
      .text_size(TEXT_SIZE)
      .text_color(t.foreground)
      .on_size_change((size, cx) => {
        const rail = size.width / (settings().zoom ?? 1) < RAIL_WIDTH;
        if (rail === this.rail) return;
        this.rail = rail;
        cx.notify();
      });
    if (this.rail) return root;
    // Like the sidebar's own lists, which each name themselves.
    if (this.bare) root.child(div().px(12).pt(6).pb(2).flex_none().text_color(t.muted).child("Fovea"));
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
            .text_size(13)
            .text_color(t.foreground)
            .child(TextView.html("detail-text", detailHtml(detail)).selectable(true)),
        );
    }
    return root
      .child(this.toolbar(t))
      .children(error ? [div().px(8).py(4).text_color(t.blocked).child(error)] : [])
      .child(
        v_flex().id("list").flex_1().min_h(0).overflow_y_scroll().track_scroll(this.scroll).px(4).children(this.body(t)),
      )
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
                .child(
                  h_flex()
                    .items_start()
                    .child(div().flex_1().min_w(0).font_semibold().child(notice.title))
                    .child(
                      this.button(t, "close-notice", "× close", (cx) => {
                        this.panel.notice = null;
                        cx.notify();
                      }),
                    ),
                )
                .child(TextView.html("notice-text", detailHtml(notice.lines.map((text) => ({ text })))).selectable(true)),
            ]
          : [],
      )
      .children(
        this.listing
          ? [div().px(8).py(3).border_t_1().border_color(t.border).truncate().text_size(11).text_color(t.muted).child("X: close  I: show info")]
          : [],
      );
  }
}
