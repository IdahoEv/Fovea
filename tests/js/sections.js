// Prints the sections for each filter in { data, filters }, read from stdin.
import { readFileSync } from "node:fs";

import { sectionsOf } from "../../assets/js/triage-panel.js";

const { data, filters } = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(filters.map((filter) => sectionsOf(data, filter))));
