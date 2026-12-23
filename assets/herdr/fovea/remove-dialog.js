// The confirmation the × opens, over the list.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";

import { button } from "./widgets.js";

export function removeHeader(panel, t) {
  const { entry } = panel.confirmation;
  return h_flex()
    .px(8)
    .py(4)
    .gap(6)
    .items_center()
    .child(
      button(t, "rm-back", "← list", (cx) => {
        panel.closeRemove();
        cx.notify();
      }),
    )
    .child(div().font_semibold().child(entry.name ?? ""));
}

export function removeBody(panel, t) {
  const confirmation = panel.confirmation;
  const plan = confirmation.plan;
  const body = v_flex().id("remove").flex_1().min_h(0).overflow_y_scroll().px(10).py(6).gap(6).text_size(12);
  if (!plan) {
    return body.child(div().text_color(t.blocked).child(confirmation.error || "Reading…"));
  }
  const selected = panel.selectedChoice();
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
            panel.selectChoice(option.action);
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
            await panel.confirmRemove();
            cx.notify();
          });
        })
        .child(confirmation.busy ? "Working…" : `Confirm ${selected.label}`),
    );
  }
  actions.child(
    button(t, "rm-cancel", "Cancel", (cx) => {
      panel.closeRemove();
      cx.notify();
    }),
  );
  return body.child(actions);
}
