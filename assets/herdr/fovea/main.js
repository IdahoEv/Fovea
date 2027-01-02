// The Fovea Triage List in herdr. `fovea panel` decides rows, order and text, `triage-panel.js` keeps the
// state, and this draws it. Rows can be hidden; the × writes only through `fovea remove`.
import { View, div } from "gpui-kit";
import { h_flex, ScrollHandle, TextView, v_flex } from "gpui-base";
import { checking, exec, focused, nextCommand, props, run, settings, theme, window as appWindow } from "herdr";

import { front } from "./front.js";
import { ListMode } from "./list-mode.js";
import { removeBody, removeHeader } from "./remove-dialog.js";
import { entryRows, tagsWidth, TEXT_SIZE } from "./row.js";
import { detailHtml, PARKED_KEY, TriagePanel, visibleRows } from "./triage-panel.js";
import { button } from "./widgets.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;
const FOCUS_MS = 250;
// Narrower than this, the sidebar has folded to a rail.
const RAIL_WIDTH = 160;

export default class Triage extends View {
  init(_props, cx) {
    this.panel = new TriagePanel((args) => exec("fovea", args, { timeout: 60000 }));
    this.opened = { expanded: new Set(), peeked: new Set() };
    this.showDetail = false;
    this.handle = cx.focus_handle();
    this.scroll = ScrollHandle.new();
    this.list = new ListMode(this.panel, this.opened, {
      rows: () => visibleRows(this.panel.sections(), this.opened.expanded),
      focused,
      takeKeyboard: () => this.handle.focus(),
      focusPane: (pane) => run("pane.focus", { pane }),
      reveal: (child) => this.scroll.scroll_to_item(child),
      jump: (entry, cx) => this.jump(entry, cx),
      resume: (entry, cx) => this.resume(entry, cx),
      show: (entry, cx) => this.show(entry, cx),
      openRemove: (entry, cx) => this.openRemove(entry, cx),
      park: (entry, cx) => this.park(entry, cx),
    });
    if (checking()) return;
    cx.spawn(async (cx) => {
      for (;;) {
        const command = await nextCommand();
        if (command === "list" && !this.rail) this.list.enter();
        cx.notify();
      }
    });
    // Clicking back into the same terminal redraws nothing, so list mode would look left on.
    cx.timer.every(FOCUS_MS, (cx) => {
      if (this.list.lost(this.handle.is_focused())) cx.notify();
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

  press(keystroke, cx) {
    if (!this.list.press(keystroke, cx)) return;
    cx.stop_propagation();
    cx.notify();
  }

  jump(entry, cx) {
    this.go(() => this.panel.jump(entry), cx);
  }

  resume(entry, cx) {
    this.go(() => this.panel.resume(entry), cx);
  }

  go(find, cx) {
    cx.spawn(async (cx) => {
      const target = await find();
      if (target === null) return;
      if (target.terminal || target.argv) {
        this.list.end();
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

  park(entry, cx) {
    cx.spawn(async (cx) => {
      await this.panel.togglePark(entry);
      cx.notify();
    });
  }

  parkedTitle(t, count) {
    const open = this.opened.expanded.has(PARKED_KEY);
    return div()
      .id("parked-title")
      .px(8)
      .pt(8)
      .rounded(5)
      .border(1)
      .border_color(this.listing && this.list.cursor === PARKED_KEY ? t.accent : t.dim + "00")
      .cursor_pointer()
      .text_size(11)
      .text_color(t.dim)
      .on_click((_e, cx) => {
        if (open) this.opened.expanded.delete(PARKED_KEY);
        else this.opened.expanded.add(PARKED_KEY);
        cx.notify();
      })
      .child(`${open ? "▾" : "▸"} Parked (${count})`);
  }

  unhide(entry, cx) {
    cx.spawn(async (cx) => {
      await this.panel.unhide(entry);
      cx.notify();
    });
  }

  toolbar(t) {
    const { group, project } = this.panel.filter;
    const choice = (name, value) =>
      button(t, name, `${name}: ${value}`, (cx) => {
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
      .child(choice("host", this.panel.hostName() || "all"))
      .child(
        button(t, "detail", `detail: ${this.showDetail ? "on" : "off"}`, (cx) => {
          this.showDetail = !this.showDetail;
          cx.notify();
        }),
      )
      .child(
        button(t, "hidden", `show hidden: ${this.panel.showHidden ? "on" : "off"}`, (cx) => {
          cx.spawn(async (cx) => {
            await this.panel.toggleShowHidden();
            cx.notify();
          });
        }),
      );
  }

  body(t) {
    const { data, error } = this.panel;
    const muted = (text) => [div().px(8).text_color(t.muted).child(text)];
    if (!data) return error ? [] : muted("Reading…");
    const sections = this.panel.sections();
    this.tagsWidth = tagsWidth(sections);
    if (!sections.length) return muted("Nothing open.");
    const rows = (section, i) => section.entries.flatMap((e) => entryRows(this, t, e, 0, `s${i}`));
    return sections.flatMap((section, i) => {
      if (section.parked) {
        const open = this.opened.expanded.has(PARKED_KEY);
        return [this.parkedTitle(t, section.entries.length), ...(open ? rows(section, i) : [])];
      }
      const title = div().px(8).pt(8).text_size(11).text_color(t.dim).child(`${section.title} (${section.entries.length})`);
      return [...(section.title ? [title] : []), ...rows(section, i)];
    });
  }

  render() {
    const t = theme();
    this.listing = this.list.sync(this.handle.is_focused());
    this.current = focused()?.terminal;
    this.bare = props()?.bare === true;
    const root = v_flex()
      .id("root")
      // Focusable only in list mode, so a click never takes the keyboard from the terminal.
      .when(this.list.active, (el) => el.track_focus(this.handle).on_key_down((e, cx) => this.press(e.keystroke, cx)))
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
      return root.child(removeHeader(this.panel, t)).child(removeBody(this.panel, t));
    }
    if (detail !== null) {
      return root
        .child(
          h_flex().px(8).py(4).child(
            button(t, "back", "← list", (cx) => {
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
                      button(t, "close-notice", "× close", (cx) => {
                        this.panel.notice = null;
                        cx.notify();
                      }),
                    ),
                )
                .child(TextView.html("notice-text", detailHtml(notice.lines.map((text) => ({ text })))).selectable(true))
                .children(notice.resume ? [button(t, "resume", "resume", (cx) => this.resume(notice.resume, cx))] : []),
            ]
          : [],
      )
      .children(
        this.listing
          ? [div().px(8).py(3).border_t_1().border_color(t.border).truncate().text_size(11).text_color(t.muted).child("R: resume  X: close  I: show info  P: park")]
          : [],
      );
  }
}
