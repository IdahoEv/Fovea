// The statusline of a pane's agent, for agents that can't draw one (Claude draws its own).
// Use it as a layout's pane `header` at the bottom; other panes show their title.
import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, exec, panes, props, terminals, theme, window as appWindow } from "herdr";

const REFRESH_MS = 10000;
const WITHOUT_FOOTER = ["claude", "shell"];

export default class Footer extends View {
  init(_props, cx) {
    this.lines = [];
    this.busy = false;
    if (checking()) return;
    cx.timer.every(REFRESH_MS, (cx) => {
      if (appWindow()?.visible !== false) this.refresh(cx);
    });
    this.refresh(cx);
  }

  terminal() {
    const given = props()?.terminal;
    return given ?? panes().find((p) => p.pane === props()?.pane)?.terminal;
  }

  refresh(cx) {
    const address = this.terminal();
    const program = terminals().find((t) => t.address === address)?.program?.key;
    if (!address || WITHOUT_FOOTER.includes(program)) {
      if (this.lines.length) {
        this.lines = [];
        cx.notify();
      }
      return;
    }
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      try {
        const result = await exec("fovea", ["footer", "--terminal", address], { timeout: 30000 });
        this.lines = result.code === 0 ? JSON.parse(result.stdout).lines : [];
      } catch {
        this.lines = [];
      }
      this.busy = false;
      cx.notify();
    });
  }

  span(t, span, id) {
    const text = div().flex_none().text_color(span.color ?? t.muted).child(span.text);
    if (span.bold) text.font_semibold();
    if (!span.link) return text;
    return text.id(id).cursor_pointer().on_click((_e, cx) => cx.open_url(span.link));
  }

  render() {
    const t = theme();
    const root = v_flex().size_full().justify_center().px(8).text_size(11).overflow_hidden();
    if (!this.lines.length) {
      const pane = panes().find((p) => p.pane === props()?.pane);
      return root.child(div().truncate().text_color(t.dim).child(pane?.title ?? ""));
    }
    return root.children(
      this.lines.map((line, i) => h_flex().children(line.map((span, j) => this.span(t, span, `l${i}-${j}`)))),
    );
  }
}
