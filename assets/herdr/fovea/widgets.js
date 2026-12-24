// Controls the Triage List's parts share.
import { div } from "gpui-kit";

export function button(t, id, label, onClick) {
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
