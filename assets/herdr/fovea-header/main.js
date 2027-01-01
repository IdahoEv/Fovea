// The single most urgent alert, across the top of herdr. `fovea header` chooses it; this draws it.
// Use it as a layout block about 44px tall; it draws nothing while nothing needs attention.
import { View, div } from "gpui-kit";
import { h_flex, TextView, v_flex } from "gpui-base";
import { checking, exec, theme, window as appWindow } from "herdr";

import { front } from "./front.js";
import { detailHtml, TriagePanel } from "./triage-panel.js";
import { button } from "./widgets.js";

const READ_MS = 10000;
const REFRESH_MS = 60000;
// Both outlast their exec timeouts so a stalled command does not block later ticks forever.
const READ_DEADLINE_MS = 35000;
const REFRESH_DEADLINE_MS = 90000;

export default class Header extends View {
  init(_props, cx) {
    this.panel = new TriagePanel((args) => exec("fovea", args, { timeout: 60000 }));
    this.alert = null;
    this.error = "";
    this.noticeFor = "";
    this.readDeadline = 0;
    this.reads = 0;
    this.refreshDeadline = 0;
    this.refreshes = 0;
    if (checking()) return;
    this.keep(cx, READ_MS, (cx) => this.read(cx));
    // Keeps PRs and other hosts current while no Triage List is open.
    this.keep(cx, REFRESH_MS, () => this.refreshDue());
  }

  keep(cx, ms, update) {
    cx.timer.every(ms, (cx) => {
      if (appWindow()?.visible !== false) cx.spawn(update);
    });
    cx.spawn(update);
  }

  async refreshDue() {
    if (Date.now() < this.refreshDeadline) return;
    const asked = ++this.refreshes;
    this.refreshDeadline = Date.now() + REFRESH_DEADLINE_MS;
    try {
      await this.panel.refreshDue();
    } finally {
      if (asked === this.refreshes) this.refreshDeadline = 0;
    }
  }

  async read(cx) {
    if (Date.now() < this.readDeadline) return;
    const asked = ++this.reads;
    this.readDeadline = Date.now() + READ_DEADLINE_MS;
    let alert = null;
    let error = "";
    try {
      const result = await exec("fovea", ["header"], { timeout: 30000 });
      if (result.code !== 0) throw new Error(result.stderr.trim() || "fovea header failed");
      alert = JSON.parse(result.stdout).alert;
    } catch (e) {
      error = String(e.message ?? e);
    }
    if (asked !== this.reads) return;
    this.alert = alert;
    this.error = error;
    this.readDeadline = 0;
    if (this.identity() !== this.noticeFor) this.panel.notice = null;
    cx.notify();
  }

  identity() {
    return this.alert ? `${this.alert.host}:${this.alert.session_id}` : "";
  }

  jump(cx) {
    const alert = this.alert;
    const forId = this.identity();
    this.noticeFor = forId;
    cx.spawn(async (cx) => {
      const target = await this.panel.jump(alert);
      if (target === null) return;
      if (target.terminal || target.argv) {
        front(target);
      } else if (this.identity() !== forId) {
        this.panel.notice = null;
        return;
      }
      cx.notify();
    });
  }

  // Shown when no terminal can safely be focused: why, then the command to run by hand.
  fallback(t, { lines }) {
    const command = lines.length > 1 ? lines.at(-1) : "";
    const reason = (command ? lines.slice(0, -1) : lines).join("; ");
    return h_flex()
      .items_center()
      .gap(8)
      .child(
        v_flex()
          .flex_1()
          .min_w(0)
          .child(div().truncate().text_color(t.muted).child(reason))
          .children(command ? [TextView.html("command", detailHtml([{ text: command }])).selectable(true)] : []),
      )
      .child(
        button(t, "close", "× close", (cx) => {
          this.panel.notice = null;
          cx.notify();
        }),
      );
  }

  item(t) {
    const { headline, stale } = this.alert;
    return v_flex()
      .id("alert")
      .cursor_pointer()
      .on_click((_e, cx) => this.jump(cx))
      .child(
        h_flex()
          .gap(6)
          .child(div().flex_none().font_semibold().text_color(stale ? t.dim : t.blocked).child("[!]"))
          .child(div().flex_1().min_w(0).truncate().font_semibold().text_color(stale ? t.muted : t.foreground).child(headline)),
      )
      .child(this.status(t));
  }

  // Only the request gives way when space runs out, so the waiting time stays in view.
  status(t) {
    const { cause, request, waiting, where, stale } = this.alert;
    const plain = stale ? t.dim : t.foreground;
    const fixed = (text, color) => div().flex_none().text_color(color).child(text);
    return h_flex()
      .gap(6)
      .child(fixed(request ? `${cause}:` : cause, plain).font_bold())
      .children(request ? [div().min_w(0).truncate().text_color(stale ? t.dim : t.blocked).child(request)] : [])
      .children(waiting ? [fixed(waiting, plain)] : [])
      .children(where ? [fixed(`· ${where}`, plain)] : []);
  }

  render() {
    const t = theme();
    const root = v_flex().size_full().justify_center().px(12).text_size(13).overflow_hidden();
    // A failed read must not look like "nothing needs you".
    if (this.error) return root.child(div().truncate().text_size(11).text_color(t.dim).child(`Fovea: ${this.error}`));
    if (!this.alert) return root;
    root.border_1().border_color(t.blocked);
    return root.child(this.panel.notice ? this.fallback(t, this.panel.notice) : this.item(t));
  }
}
