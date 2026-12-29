#!/usr/bin/env bash
# Pre-tool-use hook for Claude Code, run before every Bash tool call.
# Blocks a bare "python", and gates commits and version tags (release_gate.py).
#
# Reads JSON from stdin with the tool call details.
# Exit 0 = allow, Exit 2 = block.

set -euo pipefail

# Other Pythons can come first on PATH (PlatformIO puts its own there) and
# lack pytest. The gates run on the system install that has it.
export PATH="/usr/local/bin:$PATH"

INPUT=$(cat)
COMMAND=$(echo "$INPUT" | python3 -c "import sys,json; print(json.load(sys.stdin).get('tool_input',{}).get('command',''))" 2>/dev/null || echo "")

# ── Guard: block bare "python " (should be python3) ───────────────────
# Match "python " at start of command or after pipe/&&/; but NOT "python3"
if echo "$COMMAND" | grep -qE '(^|[|;&]\s*)python\s' && ! echo "$COMMAND" | grep -qE '(^|[|;&]\s*)python3\s'; then
    echo "Use python3, not python — macOS may not have python on PATH" >&2
    exit 2
fi

# ── Gate: commits and tags ────────────────────────────────────────────
case "$COMMAND" in
    *git*)
        # A gate that breaks blocks: only a clean 0 lets the command through.
        if ! echo "$INPUT" | python3 "$(dirname "$0")/release_gate.py"; then
            exit 2
        fi
        ;;
esac
exit 0
