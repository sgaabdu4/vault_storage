# Browser specs that no gate runs

Some browser specs run in no gate and in no push or pull request workflow.

- Run such a spec when it opens a page of the plan's `Surface:` line or imports a changed file.
- Commit first, then run the `spec-run` command that the full check prints.
- The check names only a spec with a literal route or a relative import; run any other one with `python3 .hooks/hard-eng.py spec-run <spec>`.
- A later commit of anything but a plan needs a new run.
