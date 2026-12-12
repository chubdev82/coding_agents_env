#!/bin/bash
# Antigravity 部分的部署：
#   - ~/.gemini/config/hooks.json 里本仓库自己的具名 hook（coding_agents_env）
#     → Stop 指向 antigravity/hooks/notify.sh。这个全局文件由 Antigravity CLI、
#     桌面 App、IDE 共用
#   - ~/.gemini/antigravity-cli/settings.json 的 statusLine
#     → antigravity/statusline/statusline.sh（只有 CLI 有状态栏）
# 由根目录 install.sh 调用，也可单独执行。幂等：只增删本仓库自己的条目，
# 其他具名 hook 和 settings 里的其他键一律保留。文件不是合法 JSON 对象时
# 不改动并失败。

set -euo pipefail

# dirname only splits on /. Git Bash started from Windows may see D:\...\script.sh.
_self=${0//\\//}
REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$_self")/.." && pwd)}"
. "$REPO_DIR/lib/runtime.sh"
GEMINI_DIR="$HOME/.gemini"
HOOKS="$GEMINI_DIR/config/hooks.json"
CLI_DIR="$GEMINI_DIR/antigravity-cli"
SETTINGS="$CLI_DIR/settings.json"
HOOK_NAME=coding_agents_env
hooks_in=""
hooks_out=""
settings_in=""
settings_out=""
cleanup() {
  rm -f ${hooks_in:+"$hooks_in"} ${hooks_out:+"$hooks_out"} \
    ${settings_in:+"$settings_in"} ${settings_out:+"$settings_out"}
}
trap cleanup EXIT

case "$(uname)" in
  MINGW*|MSYS*|CYGWIN*)
    # Antigravity runs hook and status line commands through `cmd /c` on
    # Windows. That form has not been checked against a real install, and a
    # wrong quote there fails without a message. Leave the machine untouched.
    echo "ℹ️  Antigravity：Windows 上暂不支持，未改动任何 Antigravity 配置"
    exit 0 ;;
esac

# Quote a path for inclusion in '...'. Antigravity runs commands with `sh -c`.
# The substitution must stay outside double quotes; quoting it changes the
# replacement and leaves a broken path literal.
shell_single_quote() {
  local path=$1 quoted
  quoted=${path//\'/\'\\\'\'}
  printf '%s' "$quoted"
}

# Print the file as one JSON object. An absent or blank file is {}.
# Anything else (an array, two documents, a syntax error) returns 1.
read_object() {
  local file=$1
  if [ ! -e "$file" ] || ! grep -q '[^[:space:]]' "$file" 2>/dev/null; then
    printf '{}\n'
    return 0
  fi
  jq -e -s 'length == 1 and (.[0] | type == "object")' "$file" >/dev/null 2>&1 || return 1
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

notify_target="$REPO_DIR/antigravity/hooks/notify.sh"
status_target="$REPO_DIR/antigravity/statusline/statusline.sh"
NOTIFY_CMD="bash '$(shell_single_quote "$notify_target")'"
STATUS_CMD="bash '$(shell_single_quote "$status_target")'"

# ---- read both files before changing either ----
mkdir -p "$(dirname "$HOOKS")"
hooks_in=$(mktemp "$(dirname "$HOOKS")/.hooks.json.XXXXXX")
if ! read_object "$HOOKS" > "$hooks_in"; then
  echo "Antigravity：$HOOKS 不是单个 JSON 对象，未改动任何文件" >&2
  exit 1
fi
# Only the CLI has a status line.
with_status=0
if [ -d "$CLI_DIR" ] || command -v agy >/dev/null 2>&1; then
  with_status=1
  mkdir -p "$CLI_DIR"
  settings_in=$(mktemp "$CLI_DIR/.settings.json.XXXXXX")
  if ! read_object "$SETTINGS" > "$settings_in"; then
    echo "Antigravity：$SETTINGS 不是单个 JSON 对象，未改动任何文件" >&2
    exit 1
  fi
fi

# ---- hooks.json ----
# Top-level keys are hook names. Only our key is written. `enabled` is kept:
# /hooks in the CLI turns a hook off by setting it to false.
hooks_out=$(mktemp "$(dirname "$HOOKS")/.hooks.json.XXXXXX")
jq --arg name "$HOOK_NAME" --arg notify "$NOTIFY_CMD" '
  .[$name] = ((.[$name] | if type == "object" and has("enabled") then {enabled} else {} end)
    + {Stop: [{type: "command", command: $notify, timeout: 30}]})
' "$hooks_in" > "$hooks_out"

# ---- settings.json statusLine ----
# padding, enabled and stack_with_default are the user's and are kept; type
# and command are ours.
status_note=""
if [ "$with_status" = "1" ]; then
  previous=$(jq -r '.statusLine | if type == "object" then (.command // "") else "" end | tostring' "$settings_in")
  case "$previous" in
    ""|*"/antigravity/statusline/statusline.sh"*) ;;
    *) echo "ℹ️  Antigravity：已接管 statusLine，原命令为：$previous" >&2 ;;
  esac
  settings_out=$(mktemp "$CLI_DIR/.settings.json.XXXXXX")
  # The CLI reads a boolean statusLine as {"enabled": <bool>} with no command.
  jq --arg command "$STATUS_CMD" '
    .statusLine = ((.statusLine
        | if type == "object" then . elif . == false then {enabled: false} else {} end)
      + {type: "command", command: $command})
  ' "$settings_in" > "$settings_out"
  if [ "$(jq -r '.statusLine.enabled == false' "$settings_out")" = "true" ]; then
    status_note="statusLine.enabled 为 false：状态栏不显示，待审批通知也不会触发（它由状态栏脚本发出）"
  fi
  status_line="   statusLine → $status_target"
else
  status_line="   statusLine → 未安装（没有找到 Antigravity CLI：$CLI_DIR 不存在，PATH 里也没有 agy）"
fi

publish "$hooks_out" "$HOOKS"
hooks_out=""
if [ "$with_status" = "1" ]; then
  publish "$settings_out" "$SETTINGS"
  settings_out=""
fi

echo "✅ Antigravity"
echo "   Stop hook  → $notify_target"
echo "                ${HOOKS}（具名 hook：${HOOK_NAME}）"
echo "$status_line"
if [ -n "$status_note" ]; then
  echo "   ⚠️  $status_note"
fi
