#!/bin/bash
# Antigravity events -> the shared notification core.
#
# Two callers:
#   Stop               A real hook from ~/.gemini/config/hooks.json. Antigravity
#                      reads this script's stdout as the hook result, so stdout
#                      is exactly {} and never a decision.
#   PermissionPending  Not an Antigravity event. Antigravity has no hook for a
#                      tool confirmation dialog; statusline.sh sends this when
#                      the status payload first reports one.
# send.sh prints its dry-run text on stdout. It is moved to stderr here so the
# hook result stays valid JSON.

input=$(cat)
# dirname only splits on /. Git Bash started from Windows may see D:\...\script.sh.
_self=${BASH_SOURCE[0]//\\//}
SCRIPT_DIR=$(cd "$(dirname "$_self")" && pwd)
SEND="$SCRIPT_DIR/../../lib/send.sh"

# Hook payloads use camelCase (protojson).
parsed=$(printf '%s' "$input" | jq -r '
  def s: if type == "string" then . else "" end;
  [
    (.hookEventName | s),
    (.cwd | s),
    (.workspacePaths | if type == "array" then .[0] else null end | s),
    (.terminationReason | s),
    (.conversationId | s),
    (.rootConversationId | s),
    (.transcriptPath | s)
  ] | join("\u001f")
' 2>/dev/null) || parsed=""

event=""
cwd=""
workspace=""
reason=""
conversation=""
root=""
transcript=""
# Tab is IFS whitespace, so read would drop the empty fields in front of a
# real value. Unit separator is not whitespace, and it keeps those fields.
IFS=$(printf '\037')
# A failed jq leaves parsed empty. read returns 1 on EOF; the row is then blank.
read -r event cwd workspace reason conversation root transcript <<EOF || true
$parsed
EOF
unset IFS

# cwd is empty when the conversation has no workspace.
[ -n "$cwd" ] || cwd=$workspace
# Windows payloads use backslashes. basename only splits on /.
cwd=${cwd//\\//}
project=$(basename "${cwd:-unknown}")

# The Stop payload has no assistant message. Read the reply of the turn that
# just ended from the transcript: the last PLANNER_RESPONSE with text after the
# last USER_INPUT. An earlier turn's reply is never reused.
last_response() {
  local path=$1
  path=${path//\\//}
  case "$path" in
    "~/"*) path="$HOME/${path#\~/}" ;;
  esac
  [ -n "$path" ] && [ -f "$path" ] && [ -r "$path" ] || return 0
  # A bounded read keeps a long conversation inside the hook timeout. The cut
  # first line and an unfinished last line are not JSON and are skipped.
  tail -c 2097152 "$path" 2>/dev/null | jq -Rn -r '
    reduce inputs as $line ("";
      (try ($line | fromjson) catch null) as $row
      | if ($row | type) != "object" then .
        elif $row.type == "USER_INPUT" then ""
        elif $row.type == "PLANNER_RESPONSE" and ($row.content | type) == "string"
             and $row.content != ""
        then $row.content
        else . end)
  ' 2>/dev/null
}

case "$event" in
  Stop)
    printf '{}\n'
    # NO_TOOL_CALL is a turn the model finished. Errors, limits and other
    # reasons are not a completed task. A user interrupt sends no Stop at all.
    [ "$reason" = "NO_TOOL_CALL" ] || exit 0
    # A subagent runs in its own conversation under the root one.
    if [ -n "$root" ] && [ -n "$conversation" ] && [ "$root" != "$conversation" ]; then
      exit 0
    fi
    last_response "$transcript" | bash "$SEND" stop "$project" Antigravity >&2
    ;;
  PermissionPending)
    printf '' | bash "$SEND" permission "$project" Antigravity >&2
    ;;
  *)
    # Any other hook event still gets a JSON result.
    printf '{}\n'
    ;;
esac
exit 0
