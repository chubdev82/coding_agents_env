#!/bin/bash
# GitHub Copilot CLI 部分的部署：
#   - ${COPILOT_HOME:-~/.copilot}/hooks/coding_agents_env.json
#     → agentStop / notification 两个事件指向 copilot/hooks/notify.sh
# Copilot 会加载该目录下的每个 *.json，所以只写本仓库自己的这一个文件，
# 其他 hook 文件、settings.json、config.json 一律不动。
# 由根目录 install.sh 调用，也可单独执行。幂等：文件里别人加的条目保留，
# 本仓库的条目按脚本路径识别后替换。文件不是合法 JSON 对象时不改动并失败。

set -euo pipefail

# dirname only splits on /. Git Bash started from Windows may see D:\...\script.sh.
_self=${0//\\//}
REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$_self")/.." && pwd)}"
. "$REPO_DIR/lib/runtime.sh"
COPILOT_DIR="${COPILOT_HOME:-$HOME/.copilot}"
HOOK_DIR="$COPILOT_DIR/hooks"
HOOKS="$HOOK_DIR/coding_agents_env.json"
SETTINGS="$COPILOT_DIR/settings.json"
hooks_in=""
hooks_out=""
cleanup() {
  rm -f ${hooks_in:+"$hooks_in"} ${hooks_out:+"$hooks_out"}
}
trap cleanup EXIT

# Quote a path for inclusion in '...'. Copilot runs a `bash` hook command in
# bash. The substitution must stay outside double quotes; quoting it changes
# the replacement and leaves a broken path literal.
shell_single_quote() {
  local path=$1 quoted
  quoted=${path//\'/\'\\\'\'}
  printf '%s' "$quoted"
}

# Print the file as one JSON object. An absent or blank file is {}.
# Anything else (an array, two documents, a syntax error) returns 1, and so
# does a hooks key or one of our two event lists with the wrong type.
read_object() {
  local file=$1
  if [ ! -e "$file" ] || ! grep -q '[^[:space:]]' "$file" 2>/dev/null; then
    printf '{}\n'
    return 0
  fi
  jq -e -s '
    length == 1 and (.[0] | type == "object")
    and (.[0].hooks | type == "object" or type == "null")
    and ((.[0].hooks // {}) | [.agentStop, .notification]
         | all(.[]; type == "array" or type == "null"))
  ' "$file" >/dev/null 2>&1 || return 1
  cat "$file"
}

# Put new content at dest. An existing file is written in place, which keeps
# its mode and, when dest is a symlink, the link. Unchanged content is not
# rewritten.
publish() {
  local src=$1 dest=$2
  if [ -e "$dest" ]; then
    if files_differ "$src" "$dest"; then
      cat "$src" > "$dest"
    fi
    rm -f "$src"
  else
    mv "$src" "$dest"
  fi
}

notify_target="$REPO_DIR/copilot/hooks/notify.sh"

# One handler per event. The event name is an argument: the agentStop payload
# does not carry it.
case "$(uname)" in
  MINGW*|MSYS*|CYGWIN*)
    # PATH bash on Windows is usually the WSL launcher, so name Git Bash's
    # bash.exe. `exec` starts it directly with `args`, with no shell in
    # between and so no quoting of either path.
    bash_exe=$(require_git_bash) || exit 1
    notify_path=$(cygpath -m "$notify_target")
    handlers=$(jq -n --arg exe "$bash_exe" --arg script "$notify_path" '
      def handler($event):
        {type: "command", exec: $exe, args: [$script, $event], timeoutSec: 30};
      {agentStop: handler("agentStop"), notification: handler("notification")}
    ')
    ;;
  *)
    notify_quoted=$(shell_single_quote "$notify_target")
    handlers=$(jq -n --arg command "bash '$notify_quoted'" '
      def handler($event):
        {type: "command", bash: ($command + " " + $event), timeoutSec: 30};
      {agentStop: handler("agentStop"), notification: handler("notification")}
    ')
    ;;
esac

mkdir -p "$HOOK_DIR"
hooks_in=$(mktemp "$HOOK_DIR/.coding_agents_env.XXXXXX")
if ! read_object "$HOOKS" > "$hooks_in"; then
  echo "Copilot：$HOOKS 不是单个 JSON 对象（或 hooks 的结构不对），未改动" >&2
  exit 1
fi

# No matcher on notification: the adapter picks the types, so a later change
# to that list arrives with git pull and needs no reinstall.
hooks_out=$(mktemp "$HOOK_DIR/.coding_agents_env.XXXXXX")
# Entries whose command names our script path are ours. The path is written
# inside the filter: Git Bash rewrites an argument that starts with / into a
# Windows path before a native jq.exe sees it, and the match would then fail.
jq --argjson ours "$handlers" '
  def text: if type == "string" then . else "" end;
  def mark: "/copilot/hooks/notify.sh";
  def is_ours:
    type == "object"
    and (([.bash, .command, .powershell, .exec] | any(.[]; text | contains(mark)))
         or (.args | if type == "array" then any(.[]; text | contains(mark)) else false end));
  def without_ours: (. // []) | map(select(is_ours | not));
  .version = (.version // 1)
  | .hooks = (.hooks // {})
  | .hooks.agentStop = (.hooks.agentStop | without_ours) + [$ours.agentStop]
  | .hooks.notification = (.hooks.notification | without_ours) + [$ours.notification]
' "$hooks_in" > "$hooks_out"

publish "$hooks_out" "$HOOKS"
hooks_out=""

echo "✅ Copilot"
echo "   hooks → $notify_target"
echo "           ${HOOKS}（agentStop / notification）"
# settings.json is the user's. It is only read, to explain hooks that will not run.
if [ -f "$SETTINGS" ] && jq -e '.disableAllHooks == true' "$SETTINGS" >/dev/null 2>&1; then
  echo "   ⚠️  $SETTINGS 里 disableAllHooks 为 true：Copilot 不会执行任何 hook，通知不会触发"
fi
