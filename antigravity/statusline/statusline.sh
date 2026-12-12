#!/bin/bash
# Antigravity CLI status line. The CLI writes the session state as JSON to
# stdin on every state change (at most once per 300 ms) and shows stdout.
# Missing fields are omitted. No network and no credentials. One jq process
# per run; the branch is read from .git/HEAD without starting git.
#
# This script is also the only place that can see a tool confirmation dialog:
# Antigravity has no hook for it, but the payload carries
# tool_confirmation_pending. When that first turns true for a conversation,
# hooks/notify.sh is started in the background with a PermissionPending event.

input=$(cat)
# dirname only splits on /. Git Bash started from Windows may see D:\...\script.sh.
_self=${BASH_SOURCE[0]//\\//}
SCRIPT_DIR=$(cd "$(dirname "$_self")" && pwd)
NOTIFY="$SCRIPT_DIR/../hooks/notify.sh"

parsed=$(printf '%s' "$input" | jq -r '
  def s: if type == "string" then . else "" end;
  def obj: if type == "object" then . else {} end;
  (.model | obj) as $m
  | (if ($m.display_name | s) != "" then $m.display_name else $m.id end | s) as $model
  | ($m.effort | s) as $effort
  # Quota buckets are named <family>-<window>. Show the family of the active
  # model, without the prefix; when no bucket matches, show every bucket.
  | (if $model == "" or ($model | ascii_downcase | contains("gemini"))
     then "gemini-" else "3p-" end) as $family
  | ((.quota | obj) | to_entries
     | map(select((.value | type) == "object"
                  and (.value.remaining_fraction | type) == "number"
                  and .value.disabled != true))
     | sort_by(.key)) as $buckets
  | ($buckets | map(select(.key | startswith($family)))) as $own
  # The hour-long window (5h today) is the session quota, as in the Claude
  # status line. It keeps its family prefix when every bucket is shown.
  | ((if ($own | length) > 0 then $own | map(.key |= ltrimstr($family)) else $buckets end)
     | map(.key |= (if test("(^|-)[0-9]+h$") then sub("[0-9]+h$"; "session") else . end))) as $shown
  | [
      $model,
      # The model label usually ends in the effort already: "... (High)".
      (if $effort != "" and (($model | ascii_downcase | contains("(" + ($effort | ascii_downcase) + ")")) | not)
       then $effort else "" end),
      (if ((.workspace | obj).current_dir | s) != "" then .workspace.current_dir else .cwd end | s),
      ((.vcs | obj).type | s),
      ((.context_window | obj).used_percentage
       | if type == "number" then (floor | tostring) else "" end),
      ($shown | map(.key + ":"
          + ((1 - .value.remaining_fraction) * 100 | round
             | if . < 0 then 0 elif . > 100 then 100 else . end | tostring) + "%")
        | join(" | ")),
      (if .tool_confirmation_pending == true then "1" else "" end),
      (if (.conversation_id | s) != "" then .conversation_id else .session_id end | s)
    ] | join("\u001f")
' 2>/dev/null) || parsed=""

model=""
effort=""
dir=""
vcs=""
ctx_pct=""
quota=""
pending=""
conversation=""
# Tab is IFS whitespace, so read would drop the empty fields in front of a
# real value. Unit separator is not whitespace, and it keeps those fields.
IFS=$(printf '\037')
# A failed jq leaves parsed empty. read returns 1 on EOF; the row is then blank.
read -r model effort dir vcs ctx_pct quota pending conversation <<EOF || true
$parsed
EOF
unset IFS

# Windows payloads use backslashes. basename only splits on /.
dir=${dir//\\//}
cwd_display=""
if [ -n "$dir" ]; then
  cwd_display=$(basename "$dir")
fi

# The payload names the VCS but not the branch. Walk up to the repository and
# read HEAD with builtins only. A linked worktree's .git is a file that points
# at <repo>/.git/worktrees/<name>.
branch=""
wt=""
read_git_head() {
  local d=$1 gitdir="" line="" head="" i=0
  while [ -n "$d" ] && [ "$i" -lt 40 ]; do
    if [ -d "$d/.git" ]; then
      gitdir="$d/.git"
      break
    fi
    if [ -f "$d/.git" ]; then
      IFS= read -r line < "$d/.git" || true
      line=${line%$'\r'}
      case "$line" in
        "gitdir: "*)
          gitdir=${line#gitdir: }
          gitdir=${gitdir//\\//}
          case "$gitdir" in
            /*|[A-Za-z]:*) ;;
            *) gitdir="$d/$gitdir" ;;
          esac ;;
      esac
      break
    fi
    case "$d" in
      */*) d=${d%/*} ;;
      *) break ;;
    esac
    i=$((i + 1))
  done
  [ -n "$gitdir" ] && [ -f "$gitdir/HEAD" ] || return 0
  IFS= read -r head < "$gitdir/HEAD" || true
  head=${head%$'\r'}
  case "$head" in
    "ref: refs/heads/"*) branch=${head#ref: refs/heads/} ;;
    "ref: "*) branch=${head#ref: } ;;
    # Detached HEAD: the commit id.
    ?*) branch=${head:0:7} ;;
  esac
  case "$gitdir" in
    */worktrees/*) wt=${gitdir##*/} ;;
  esac
}
case "$vcs" in
  ""|git) [ -z "$dir" ] || read_git_head "$dir" ;;
esac

line1=""
if [ -n "$model" ]; then
  line1="$model"
  if [ -n "$effort" ]; then
    line1="$line1 (effort:${effort})"
  fi
fi
if [ -n "$cwd_display" ]; then
  if [ -n "$line1" ]; then
    line1="$line1 | $cwd_display"
  else
    line1="$cwd_display"
  fi
fi
gitpart=""
if [ -n "$branch" ]; then
  gitpart="git:${branch}"
  if [ -n "$wt" ]; then
    gitpart="${gitpart}@${wt}"
  fi
fi
if [ -n "$gitpart" ]; then
  if [ -n "$line1" ]; then
    line1="$line1 | $gitpart"
  else
    line1="$gitpart"
  fi
fi

line2=""
if [ -n "$ctx_pct" ]; then
  if [ "$ctx_pct" -ge 80 ]; then
    color="31"
  elif [ "$ctx_pct" -ge 60 ]; then
    color="33"
  else
    color="32"
  fi
  filled=$((ctx_pct / 10))
  if [ "$filled" -gt 10 ]; then
    filled=10
  fi
  if [ "$filled" -lt 0 ]; then
    filled=0
  fi
  # █ / ░ as raw UTF-8 bytes. bash 3.2 drops bytes when a multibyte
  # character is appended to a string under a UTF-8 locale.
  bar=$(
    i=0
    while [ "$i" -lt 10 ]; do
      if [ "$i" -lt "$filled" ]; then
        printf '\342\226\210'
      else
        printf '\342\226\221'
      fi
      i=$((i + 1))
    done
  )
  line2=$(printf 'ctx \033[0;%sm%s\033[0;2m %s%%' "$color" "$bar" "$ctx_pct")
fi
if [ -n "$quota" ]; then
  if [ -n "$line2" ]; then
    line2="$line2 | $quota"
  else
    line2="$quota"
  fi
fi

if [ -n "$line1" ]; then
  printf '\033[2m%s\033[0m\n' "$line1"
fi
if [ -n "$line2" ]; then
  printf '\033[2m%s\033[0m\n' "$line2"
fi

# ---- approval watch ----
# The payload repeats tool_confirmation_pending on every run while the dialog
# is open. A marker file per conversation turns that into one event: created
# when the dialog appears, removed when it is gone. The usual run (no dialog,
# no marker) costs one file test and starts no process.
watch_dir=${TMPDIR:-/tmp}
watch_dir="${watch_dir%/}/coding_agents_env-antigravity-${UID:-0}"
key=${conversation//[^A-Za-z0-9_-]/}
marker="$watch_dir/${key:-none}.pending"

notify_pending() {
  local ancestor=""
  # send.sh mutes a push when the frontmost app is one of its ancestors. This
  # script has exited by the time that check runs, so the sender is an orphan
  # and its own chain ends at pid 1. Name a live ancestor instead. The parent
  # can be the `sh -c` that exits together with this script, so use its parent.
  ancestor=$(ps -o ppid= -p "$PPID" 2>/dev/null | tr -d ' ')
  case "$ancestor" in
    ''|0|1|*[!0-9]*) ancestor="" ;;
  esac
  # Detached with no inherited stdout: the CLI stops a status line that runs
  # longer than 5 seconds, and a push can take that long.
  jq -n --arg cwd "$dir" --arg conversation "$conversation" \
    '{hookEventName: "PermissionPending", cwd: $cwd, conversationId: $conversation}' 2>/dev/null \
    | NOTIFY_FOCUS_PID=$ancestor bash "$NOTIFY" >/dev/null 2>&1 &
}

if [ "$pending" = "1" ]; then
  if [ ! -e "$marker" ]; then
    mkdir -p "$watch_dir" 2>/dev/null
    # noclobber makes the create atomic: only one run sends the event.
    if ( set -C; : > "$marker" ) 2>/dev/null; then
      notify_pending
    fi
  fi
elif [ -e "$marker" ]; then
  rm -f "$marker"
fi
exit 0
