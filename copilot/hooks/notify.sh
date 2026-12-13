#!/bin/bash
# GitHub Copilot CLI events -> the shared notification core.
#
# The installed hooks pass the event name as the first argument, because the
# agentStop payload does not name its event. Without an argument the payload's
# hook_event_name is used (Copilot's PascalCase events carry one).
#
# stdout stays empty. Copilot reads a hook's stdout as its result: a decision
# for agentStop, extra context for notification. send.sh prints its dry-run
# text on stdout, so that is moved to stderr here.

input=$(cat)
# dirname only splits on /. Git Bash started from Windows may see D:\...\script.sh.
_self=${BASH_SOURCE[0]//\\//}
SCRIPT_DIR=$(cd "$(dirname "$_self")" && pwd)
SEND="$SCRIPT_DIR/../../lib/send.sh"

# camelCase events (agentStop, notification) get camelCase fields; the
# PascalCase ones (Stop) get snake_case. notification_type is snake_case in both.
parsed=$(printf '%s' "$input" | jq -r '
  def s: if type == "string" then . else "" end;
  def pick(a; b): (a | s) as $x | if $x != "" then $x else (b | s) end;
  [
    pick(.hook_event_name; .hookEventName),
    (.cwd | s),
    pick(.transcriptPath; .transcript_path),
    pick(.stopReason; .stop_reason),
    pick(.notification_type; .notificationType),
    pick(.agentId; .agent_id),
    (.timestamp | if type == "number" or type == "string" then tostring else "" end)
  ] | join("\u001f")
' 2>/dev/null) || parsed=""

named=""
cwd=""
transcript=""
reason=""
ntype=""
subagent=""
stamp=""
# Tab is IFS whitespace, so read would drop the empty fields in front of a
# real value. Unit separator is not whitespace, and it keeps those fields.
IFS=$(printf '\037')
# A failed jq leaves parsed empty. read returns 1 on EOF; the row is then blank.
read -r named cwd transcript reason ntype subagent stamp <<EOF_ROW || true
$parsed
EOF_ROW
unset IFS

event=${1:-$named}
# Windows payloads use backslashes. basename only splits on /.
cwd=${cwd//\\//}
project=$(basename "${cwd:-unknown}")

# The agentStop payload has no assistant message. Read the reply of the turn
# that just ended from the session's event log: the last assistant.message with
# text after the last user.message. An earlier turn's reply is never reused.
#
# Copilot writes the log in batches, and the hook starts before the batch with
# the final reply is on disk (it lands within about 200 ms). The same batch ends
# with a hook.start row for this very invocation, carrying the payload's
# timestamp. Wait for that row, for at most 1.5 s, then use what is there.
last_response() {
  local path=$1 stamp=$2 state="" tries=0
  path=${path//\\//}
  case "$path" in
    "~/"*) path="$HOME/${path#\~/}" ;;
  esac
  # The status line payload gives the session directory under the same name.
  if [ -n "$path" ] && [ -d "$path" ]; then
    path="${path%/}/events.jsonl"
  fi
  [ -n "$path" ] && [ -f "$path" ] && [ -r "$path" ] || return 0
  while :; do
    # A bounded read keeps a long session inside the hook timeout. The cut
    # first line and an unfinished last line are not JSON and are skipped.
    # Output: "1" or "0" (this invocation's row was seen), then the reply.
    state=$(tail -c 2097152 "$path" 2>/dev/null | jq -Rn -r --arg stamp "$stamp" '
      reduce inputs as $line ({text: "", seen: false};
        (try ($line | fromjson) catch null) as $row
        | if ($row | type) != "object" or ($row.data | type) != "object" then .
          elif $row.type == "user.message" then {text: "", seen: false}
          elif $row.type == "assistant.message"
               and ($row.data.content | type) == "string" and $row.data.content != ""
          then .text = $row.data.content
          elif $row.type == "hook.start" and $row.data.hookType == "agentStop"
               and ($row.data.input | type) == "object"
               and ($row.data.input.timestamp | tostring) == $stamp
          then .seen = true
          else . end)
      | (if .seen then "1" else "0" end), .text
    ' 2>/dev/null) || state=""
    case "$state" in
      1*) break ;;
    esac
    tries=$((tries + 1))
    # No timestamp to match, or the row never came: do not hold the session.
    if [ -z "$stamp" ] || [ "$tries" -ge 15 ]; then
      break
    fi
    sleep 0.1
  done
  # Drop the flag line.
  case "$state" in
    *"
"*) printf '%s' "${state#*
}" ;;
  esac
}

case "$event" in
  agentStop|Stop)
    # end_turn is a turn the model finished. Copilot documents no other value;
    # anything else is not treated as a completed task.
    [ "$reason" = "end_turn" ] || exit 0
    # agentStop is the main agent's event. A hook that fires inside a subagent
    # carries the subagent's id.
    [ -z "$subagent" ] || exit 0
    last_response "$transcript" "$stamp" | bash "$SEND" stop "$project" Copilot >&2
    ;;
  notification|Notification)
    case "$ntype" in
      # Both leave the session blocked until the user answers. A subagent's
      # prompt blocks it just the same, so its id is not checked.
      permission_prompt|elicitation_dialog)
        printf '' | bash "$SEND" permission "$project" Copilot >&2 ;;
      # shell_completed, shell_detached_completed, agent_completed, agent_idle
      # and future types are background progress, not a request to the user.
      *) ;;
    esac
    ;;
esac
exit 0
