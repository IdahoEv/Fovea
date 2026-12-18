// The Fovea Triage List in herdr. `fovea panel` decides rows, order and text, `triage-panel.js` keeps the
// state, and this draws it. It changes no work and no records.
import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, exec, panes, run, theme, window as appWindow } from "herdr";
import { TriagePanel } from "./triage-panel.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;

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

  entry(t, entry, depth, path) {
    const helpers = entry.helpers ?? [];
    const open = this.expanded.has(entry.key);
    const shown = helpers.filter((h) => open || h.always_shown);
    const color = entry.needs_you ? t.blocked : entry.stale || entry.done ? t.dim : t.foreground;
    const id = `${path}:${entry.key}`;
    const head = h_flex()
      .gap(6)
      .items_center()
      .child(div().flex_none().text_color(color).child(`${entry.glyph} ${entry.agent}`))
      .child(div().flex_1().min_w(0).truncate().font_semibold().text_color(color).child(entry.title))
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
      .children(entry.detail_id ? [this.button(t, `d-${id}`, "ⓘ", (cx) => this.show(entry, cx))] : []);
    const rest = [entry.status, entry.summary, entry.outcome].filter(Boolean).join("  ");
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
      .child(div().truncate().text_size(11).text_color(entry.needs_you ? t.blocked : t.muted).child(rest));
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
      .child(choice("host", host || "all"));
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
