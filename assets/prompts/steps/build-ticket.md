Implement ticket $ticket ($position of $count in this chain) until its acceptance criteria are met and the tests pass, then commit. Work on this ticket only.

If it fails an acceptance criterion or stalls after `workflow.attempt_limit` focused attempts, stop the chain: run `/open-pr --draft` with the completed tickets (pass only their ids as `--issue <a,b>`) and a note on what remains (if none completed, open no PR and report the stall). Either way, do not run `fovea next --done`: the cycle stops here.
