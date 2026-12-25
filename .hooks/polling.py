"""PreToolUse hook entry (Claude Code and Antigravity). Python compiles a script it runs from source on every call, so the checks live in command_guard, which Python loads compiled. An error of any kind, also at an import, is answered by guard_failure; Python hands an exit to no such handler, so it is caught here."""

import io
import sys
from types import TracebackType

if __name__ == "__main__":
    TEXT = sys.stdin.buffer.read().decode("utf-8-sig", "replace")

    def answer_failure(
        kind: type, error: BaseException, trace: "TracebackType | None"
    ) -> None:
        stop_clock = getattr(sys.modules.get("command_guard"), "stop_clock", None)
        if stop_clock is not None:
            stop_clock()
        from guard_failure import failure_answer

        if answer := failure_answer(TEXT, error):
            print(answer)
        sys.__excepthook__(kind, error, trace)

    sys.stdin, sys.excepthook = io.StringIO(TEXT), answer_failure

try:
    from command_guard import decision, respond

    CODE = respond(decision) if __name__ == "__main__" else 0
except SystemExit as stop:
    if __name__ == "__main__":
        sys.excepthook(SystemExit, stop, stop.__traceback__)
    raise
if __name__ == "__main__":
    raise SystemExit(CODE)
