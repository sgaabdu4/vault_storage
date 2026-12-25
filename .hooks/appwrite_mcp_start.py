"""The `mcp` start lines of the generated Appwrite start script: an installed server of the pinned version, else `uvx`, and the lines that an update moves."""

import re

from local_stack import EXACT

MCP_ENV = 'APPWRITE_ENDPOINT="$endpoint" APPWRITE_PROJECT_ID="$project" APPWRITE_API_KEY="$(cat .local-stack/appwrite-key)" '
MCP_LAUNCH = MCP_ENV + "exec uvx mcp-server-appwrite@"
MCP_PIN = re.compile(rf"(?m)^([ \t]*{re.escape(MCP_LAUNCH)}){EXACT}$")
MCP_KEY = '  [ -s .local-stack/appwrite-key ] || { echo "Start the local stack first: sh scripts/local-stack.sh" >&2; exit 1; }\n'
# `uvx` holds the lock of the uv cache while the server runs; an installed tool of the same version does not (#1620).
MCP_INSTALLED = (
    """  installed="$(uv tool dir 2>/dev/null || :)/mcp-server-appwrite/bin/mcp-server-appwrite"
  if [ -x "$installed" ] && uv tool list 2>/dev/null | grep -qxF 'mcp-server-appwrite v{mcp}'; then
    """
    + MCP_ENV
    + """exec "$installed"
  fi
"""
)
MCP_INSTALLED_PIN = re.compile(rf"(grep -qxF 'mcp-server-appwrite v){EXACT}(')")
MCP_BARE = re.compile(
    rf"(?m)^({re.escape(MCP_KEY)})(?=  {re.escape(MCP_LAUNCH)}{EXACT}\nfi$)"
)


def installed_lines(server: str) -> str:
    return MCP_INSTALLED.format(mcp=server)


def moved_start(script: str, server: str) -> str:
    """The script with the pins of the generated `mcp` start at `server`, and a generated start that still runs `uvx` alone given its installed-server lines; edited lines stay."""
    script = MCP_INSTALLED_PIN.sub(rf"\g<1>{server}\2", script)
    script = MCP_PIN.sub(rf"\g<1>{server}", script)
    return MCP_BARE.sub(lambda found: found[1] + installed_lines(server), script)
