// The statusline of a pane's agent; `fovea footer` decides which panes get one.
// Use it as a layout's pane `header` at the bottom; other panes show their title.
import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, exec, panes, props, settings, terminals, theme, window as appWindow } from "herdr";

const REFRESH_MS = 10000;
const WITHOUT_FOOTER = ["shell"];
const DEFAULT_FONT_SIZE = 14;
// The proportional UI font looks smaller than the terminal's monospace at the same size.
const SCALE = 1.1;
const LIFT = 0.35;

// The statusline's colors are too faint here; pulling them toward the foreground works light and dark.
function lift(color, toward) {
  const channel = (hex, i) => parseInt(hex.slice(i, i + 2), 16);
  const mix = (i) => Math.round(channel(color, i) * (1 - LIFT) + channel(toward, i) * LIFT);
  return `#${[1, 3, 5].map((i) => mix(i).toString(16).padStart(2, "0")).join("")}`;
}

export default class Footer extends View {
  init(_props, cx) {
    this.lines = [];
    this.blank = false;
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
      if (this.lines.length || this.blank) {
        this.lines = [];
        this.blank = false;
        cx.notify();
      }
      return;
    }
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      try {
        const result = await exec("fovea", ["footer", "--terminal", address], { timeout: 30000 });
        const found = result.code === 0 ? JSON.parse(result.stdout) : {};
        this.lines = found.lines ?? [];
        this.blank = found.blank === true;
      } catch {
        this.lines = [];
        this.blank = false;
      }
      this.busy = false;
      cx.notify();
    });
  }

  span(t, span, id) {
    const text = div().flex_none().text_color(span.color ? lift(span.color, t.foreground) : t.foreground).child(span.text);
    if (span.bold) text.font_semibold();
    if (!span.link) return text;
    return text.id(id).cursor_pointer().on_click((_e, cx) => cx.open_url(span.link));
  }

  render() {
    const t = theme();
    const size = (settings().font_size ?? DEFAULT_FONT_SIZE) * SCALE;
    // A tight line height keeps both statusline lines inside the header.
    const root = v_flex().size_full().justify_center().px(8).text_size(size).line_height(`${Math.round(size * 1.3)}px`).overflow_hidden();
    if (this.blank) return root;
    if (!this.lines.length) {
      const pane = panes().find((p) => p.pane === props()?.pane);
      return root.child(div().truncate().text_color(t.dim).child(pane?.title ?? ""));
    }
    return root.children(
      this.lines.map((line, i) => h_flex().children(line.map((span, j) => this.span(t, span, `l${i}-${j}`)))),
    );
  }
}
