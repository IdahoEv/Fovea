// Puts a jump's target in front of the user.
import { panes, run, spaces } from "herdr";

// A new tab in this computer's space of that name, made with it if there is none.
function openTab({ argv, folder, name, space }) {
  const tab = { argv, ...(folder ? { folder } : {}) };
  const found = spaces().find((s) => s.name === space && !s.machine);
  if (found) run("tab.new", { space: found.id, name, ...tab });
  else run("space.new", { name: space, tab: name, machine: "", ...tab });
}

// A terminal without a pane, such as a sub-agent, can only be peeked at.
export function front(target) {
  if (target.argv) return openTab(target);
  const { terminal } = target;
  const pane = panes().find((p) => p.terminal === terminal);
  if (pane) run("pane.focus", { pane: pane.pane });
  else run("terminal.peek", { terminal });
}
