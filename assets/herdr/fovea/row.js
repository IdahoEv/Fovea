// One Triage List row and the helper rows under it, drawn from the view's state.
import { div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";

import { shownHelpers, tagChars } from "./triage-panel.js";
import { button } from "./widgets.js";

export const TEXT_SIZE = 13;
const COLUMN_GAP = 6;
// Monospace, so the tags column can be sized from its character count.
const TAG_FONT = "JetBrains Mono";
const TAG_CHAR_WIDTH = TEXT_SIZE * 0.6;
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

export const tagsWidth = (sections) => Math.ceil(tagChars(sections) * TAG_CHAR_WIDTH);

function removeButton(t, id, onClick) {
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

function statusGlyph(t, state) {
  if (state === "working") return svg("mods/workspace-chrome/spinner.svg").size(12).mx(1).flex_none().text_color(t.working).spin(900);
  if (state === "waiting" || state === "blocked") return div().size(14).flex_none().rounded(4).bg(t.blocked + "26").text_size(10.5).font_bold().text_color(t.blocked).flex().items_center().justify_center().child("!");
  if (state === "idle") return div().size(7).mx(3).flex_none().rounded(4).border(1.5).border_color(t.idle ?? t.dim);
  if (state === "ended" || state === "done") return div().size(7).mx(3).flex_none().rounded(4).bg(t.done ?? t.dim);
  return div().size(7).mx(3).flex_none().rounded(4).bg(t.dim + "00");
}

export function entryRows(view, t, entry, depth, path) {
  const helpers = entry.helpers ?? [];
  const open = view.opened.expanded.has(entry.key);
  const shown = shownHelpers(entry, view.opened.expanded);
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
    .child(div().w(view.tagsWidth).flex_none().truncate().font_family(TAG_FONT).text_color(color).child(entry.tags ?? ""))
    .child(div().flex_1().min_w(0).truncate().font_semibold().text_color(color).child(entry.name ?? ""))
    .children(
      helpers.length
        ? [
            button(t, `x-${id}`, `${open ? "▾" : "▸"}${helpers.length}`, (cx) => {
              if (open) view.opened.expanded.delete(entry.key);
              else view.opened.expanded.add(entry.key);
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
        .child(statusGlyph(t, entry.state)),
    )
    .children(
      entry.hidden
        ? [button(t, `un-${id}`, "unhide", (cx) => view.unhide(entry, cx))]
        : [],
    )
    // The sidebar has no room for these; list mode's `p`, `i` and `x` do the same.
    .children(!view.bare && entry.park_id ? [button(t, `p-${id}`, entry.parked ? "unpark" : "park", (cx) => view.park(entry, cx))] : [])
    .children(!view.bare && entry.detail_id ? [button(t, `d-${id}`, "ⓘ", (cx) => view.show(entry, cx))] : [])
    .children(!view.bare && entry.remove_id ? [removeButton(t, `rm-${id}`, (cx) => view.openRemove(entry, cx))] : []);
  const detail = entry.detail ?? "";
  // A parked row's reason and blocker show even with detail off.
  const parkNoted = entry.parked && entry.kind !== "helper";
  const row = v_flex()
    .id(`e-${id}`)
    .pl(8 + depth * 16)
    .pr(8)
    .py(3)
    .rounded(5)
    .border(1)
    .border_color(view.listing && view.list.cursor === entry.key ? t.accent : t.dim + "00")
    .cursor_pointer()
    .hover((s) => s.bg(t.hover))
    .when(Boolean(entry.terminal) && entry.terminal === view.current, (el) => el.bg(t.selected))
    .on_click((_e, cx) => view.jump(entry, cx))
    .child(head)
    .when((parkNoted || view.showDetail || view.opened.peeked.has(entry.key)) && Boolean(detail), (el) =>
      el.child(div().pl(12 + 16 + 16 + view.tagsWidth + COLUMN_GAP * 4).truncate().text_size(11).text_color(entry.needs_you ? t.blocked : t.muted).child(detail)),
    );
  return [row, ...shown.flatMap((h) => entryRows(view, t, h, depth + 1, id))];
}
