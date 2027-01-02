// Keyboard control of a Triage List, for any UI: the cursor, what each key does, and when the list
// holds the keyboard. The UI supplies `host` with rows(), focused(), takeKeyboard(), focusPane(pane),
// reveal(child), jump(entry, context), show(entry, context), openRemove(entry, context), park(entry, context) and
// resume(entry, context).

const LIST_KEYS = { up: "up", k: "up", down: "down", j: "down", enter: "open", right: "more", left: "less", escape: "leave", x: "remove", i: "detail", p: "park", r: "resume" };

export const listAction = (keystroke) => LIST_KEYS[keystroke] ?? null;

// Where the keyboard starts: the session on screen, else where it was left.
export function startKey(rows, terminal, previous) {
  const at = (test) => rows.find(({ entry }) => test(entry))?.entry.key;
  return at((e) => terminal && e.terminal === terminal) ?? at((e) => e.key === previous) ?? rows[0]?.entry.key ?? "";
}

export function stepKey(rows, key, delta) {
  const from = rows.findIndex(({ entry }) => entry.key === key);
  const to = from < 0 ? 0 : Math.min(Math.max(from + delta, 0), rows.length - 1);
  return rows[to]?.entry.key ?? "";
}

export class ListMode {
  // `opened` holds the `expanded` and `peeked` row keys, which clicks change too.
  constructor(panel, opened, host) {
    this.panel = panel;
    this.opened = opened;
    this.host = host;
    this.active = false;
    this.listing = false;
    this.cursor = "";
    this.from = "";
  }

  // Takes the keyboard, remembering the pane to hand it back to.
  enter() {
    const now = this.host.focused();
    if (now?.pane) this.from = now.pane;
    this.panel.closeDetail();
    this.panel.closeRemove();
    this.cursor = startKey(this.host.rows(), now?.terminal, this.cursor);
    this.reveal();
    this.active = true;
    this.host.takeKeyboard();
  }

  end() {
    this.active = false;
  }

  // Whether the list is being driven right now, ending list mode if the keyboard went elsewhere.
  sync(focused) {
    this.listing = this.active && focused;
    // Selecting text in the detail moves focus inside the UI, where Esc must still work.
    if (!this.listing && !this.covered()) this.active = false;
    return this.listing;
  }

  // True when a redraw is due to notice that the keyboard has gone.
  lost(focused) {
    return this.listing && !focused;
  }

  // Whether the dialog or the detail, read or still loading, holds the list's keys.
  covered() {
    return this.panel.confirmation !== null || this.panel.detailOpen();
  }

  reveal() {
    const row = this.host.rows().find(({ entry }) => entry.key === this.cursor);
    if (row) this.host.reveal(row.child);
  }

  // False for a key that is not the list's.
  press(keystroke, context) {
    const action = listAction(keystroke);
    if (!action) return false;
    // The dialog and the detail cover the list, so only Esc acts there.
    if (this.covered()) {
      if (action === "leave") this.uncover();
    } else this.act(action, context);
    return true;
  }

  uncover() {
    if (this.panel.confirmation !== null) this.panel.closeRemove();
    else this.panel.closeDetail();
    this.reveal();
  }

  act(action, context) {
    if (action === "up" || action === "down") return this.step(action === "up" ? -1 : 1);
    if (action === "leave") return this.leave();
    const entry = this.host.rows().find((r) => r.entry.key === this.cursor)?.entry;
    if (!entry) return;
    if (entry.section) return this.toggleSection(entry.key, action);
    if (action === "park") {
      if (entry.park_id) this.host.park(entry, context);
    } else if (action === "open") this.host.jump(entry, context);
    else if (action === "resume") this.host.resume(entry, context);
    else if (action === "remove") {
      if (entry.remove_id) this.host.openRemove(entry, context);
    } else if (action === "detail") {
      if (entry.detail_id) this.host.show(entry, context);
    } else this.unfold(entry.key, action === "more");
  }

  step(delta) {
    this.cursor = stepKey(this.host.rows(), this.cursor, delta);
    this.reveal();
  }

  unfold(key, open) {
    for (const set of [this.opened.peeked, this.opened.expanded]) {
      if (open) set.add(key);
      else set.delete(key);
    }
  }

  toggleSection(key, action) {
    const open = action === "more" || (action === "open" && !this.opened.expanded.has(key));
    if (action === "more" || action === "less" || action === "open") this.unfold(key, open);
  }

  leave() {
    if (!this.from) return;
    this.active = false;
    this.host.focusPane(this.from);
  }
}
