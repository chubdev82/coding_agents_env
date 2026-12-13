# copilot — GitHub Copilot CLI

支持 GitHub Copilot CLI（终端里的 `copilot` 命令）的回合结束通知和待审批通知。
只用 Copilot 的原生 hooks，不依赖 Claude Code。不做状态栏，原因见
[为什么没有状态栏](#为什么没有状态栏)。

在 Copilot CLI 1.0.125（macOS）上实测。Windows 的写法没有在真实安装上验证，
见[限制](#限制)。VS Code 里的 Copilot 和云端 agent 不在范围内。

## 通知：`hooks/notify.sh`

适配层只把事件翻译成 [`lib/send.sh`](../lib/README.md) 的调用；开关、文案、
前台静音和 Telegram / Discord / macOS 桌面推送都在共用内核里。

| Copilot 事件 | `send.sh` kind | 说明 |
|---|---|---|
| `agentStop`，`stopReason=end_turn` | `stop` | 主 agent 结束一轮。摘要取自会话记录 |
| `notification`，类型 `permission_prompt` | `permission` | 审批框弹出。只在真的弹框时触发，自动批准的调用不触发 |
| `notification`，类型 `elicitation_dialog` | `permission` | Copilot 弹出问题等你回答。和待审批归为一类：会话都卡在等你 |
| `notification` 的其他类型（`shell_completed`、`shell_detached_completed`、`agent_completed`、`agent_idle`） | 不推送 | 后台任务的进度，不是在等你 |
| 带 `agentId` 的 `agentStop` | 不推送 | hook 在子 agent 里触发时才有这个字段 |

Copilot 的主会话没有等输入（idle）事件，`NOTIFY_ON_IDLE` 对它不起作用。问题
弹框走的是 `NOTIFY_ON_PERMISSION`，所以 `NOTIFY_ON_IDLE=0` 不会把它静音。

实测的几个行为：

- 用 Ctrl+C 中断回合不触发 `agentStop`，不会误报完成。
- `/exit` 只触发 `sessionEnd`，本仓库没有注册它。
- 在问题弹框上按 Esc 只取消这一次提问，agent 接着把这一轮做完，照常触发
  `agentStop`。
- `copilot -p` 单次模式同样触发 `agentStop`，会照常推送。
- Copilot 自带的 `notifications` 设置（桌面通知，默认关）关着时，`notification`
  hook 照样触发。两者互不影响，可以同时开。

### 事件名从哪来

`agentStop` 的负载里没有事件名，只有 `sessionId`、`timestamp`、`cwd`、
`transcriptPath`、`stopReason`、`stop_hook_active`。所以安装的 hook 命令把事件名
作为第一个参数传给脚本：`notify.sh agentStop`、`notify.sh notification`。没有
参数时脚本读负载里的 `hook_event_name`（Copilot 的 PascalCase 事件如 `Stop` 会带）。

### 摘要从哪来

`agentStop` 的负载里没有最后一条回复，只有 `transcriptPath`，指向会话目录下的
`events.jsonl`。适配层读这个文件末尾最多 2 MB，取最后一条 `user.message` 之后、
最后一条有正文的 `assistant.message`。本回合没有正文时不带摘要，不会拿上一
回合的回复顶替。文件缺失或读不了时仍然通知，只是没有摘要。

Copilot 是成批写这个文件的：hook 启动的那一刻，带最后一条回复的那一批还没
落盘（实测在 200 毫秒内写入）。同一批的末尾是一条记录本次 hook 调用的
`hook.start`，里面的 `timestamp` 和负载里的相同。适配层等这一行出现再取摘要，
最多等 1.5 秒；等不到就用当时已有的内容。负载里没有 `timestamp` 时不等。

### hook 的输出

Copilot 把 hook 的 stdout 当作结果读：`agentStop` 可以返回 `decision: "block"`
让 agent 继续，`notification` 可以返回 `additionalContext`。本脚本的 stdout
始终为空，不改变任何流程。`NOTIFY_DRY_RUN=1` 时 `send.sh` 的预览文本改走
stderr。

`agentStop` 是同步执行的，Copilot 会等它退出。终端在前台时前台静音直接跳过
推送，不联网；人不在时才会多等一次推送的时间。`notification` 按官方文档是
异步的，不阻塞会话。

## 为什么没有状态栏

Copilot 支持自定义状态栏（`settings.json` 的 `statusLine`），但：

- 自带的页脚已经显示目录、git 分支、模型和本会话用量，`/statusline` 还能勾选
  context、配额等项目。
- 自定义状态栏是追加在页脚下面的一行，不是替换。再做一个会和页脚重复。
- 传给脚本的数据里没有分支，也没有配额。

## 部署逻辑（`install.sh`）

```bash
bash install.sh copilot   # 只安装 Copilot
bash install.sh           # 自动检测已安装的 agent
```

自动检测只看 `${COPILOT_HOME:-$HOME/.copilot}` 目录是否存在。PATH 里有 `copilot`
不算：AWS Copilot CLI 的命令也叫这个名字。Copilot CLI 运行过一次就会有这个
目录；没有时用 `bash install.sh copilot` 指定。

`copilot/install.sh` 只写一个文件：`${COPILOT_HOME:-$HOME/.copilot}/hooks/coding_agents_env.json`。
Copilot 会加载这个目录下的每个 `*.json` 并把同一事件的 hook 合在一起执行，所以
不需要改别人的文件。`settings.json`、`config.json` 和其他 hook 文件一律不动。

```json
{
  "version": 1,
  "hooks": {
    "agentStop": [
      { "type": "command", "bash": "bash '<仓库>/copilot/hooks/notify.sh' agentStop", "timeoutSec": 30 }
    ],
    "notification": [
      { "type": "command", "bash": "bash '<仓库>/copilot/hooks/notify.sh' notification", "timeoutSec": 30 }
    ]
  }
}
```

- `notification` 不加 `matcher`。推送哪些类型由适配层决定，以后调整随
  `git pull` 生效，不用重装。
- 这个文件里别人加的条目和其他键保留。本仓库的条目按命令里的
  `/copilot/hooks/notify.sh` 识别，重装时替换，不会重复。
- 文件不是单个 JSON 对象，或 `hooks`、`hooks.agentStop`、`hooks.notification`
  的类型不对时，安装失败，文件不改。空文件按 `{}` 处理。已有文件原地写入，
  权限和软链都保留；内容没变就不写。
- `settings.json` 里 `disableAllHooks` 为 `true` 时安装照常完成，并提示 hook
  不会执行。这个文件只读不写。

Windows（Git Bash）下条目换成 `exec` 加 `args`：`exec` 是 Git Bash 的 `bash.exe`
绝对路径，`args` 是脚本路径和事件名。Copilot 直接启动这个程序，中间没有
shell，路径里的空格和引号不需要转义，也不会误用 PATH 里的 WSL `bash`。找不到
Git Bash 时安装失败，不写文件。

代码不拷贝，脚本更新随 `git pull` 生效；仓库移动位置后重跑安装。hook 在新开
的 Copilot 会话里生效，会话里用 `/env` 可以看到已加载的 hooks。

## 配置

密钥和开关只放在 `~/.config/coding_agents_env/notify.env`。

- `COPILOT_NOTIFY_ON_STOP`、`COPILOT_NOTIFY_ON_PERMISSION`：分别控制回合结束
  和待审批（含问题弹框）；未设置时继承公共 `NOTIFY_ON_STOP` /
  `NOTIFY_ON_PERMISSION`。
- 渠道、桌面通知、前台静音同样支持 `COPILOT_` 前缀，例如
  `COPILOT_DISCORD_WEBHOOK_URL`、`COPILOT_DESKTOP_NOTIFY`。Telegram 的 token 和
  chat_id 要成对覆盖，规则见[共用内核](../lib/README.md)。
- `COPILOT_NOTIFY_DEBUG=1`（或公共 `NOTIFY_DEBUG=1`）时，日志写入
  `${CODING_AGENTS_ENV_DIR:-$HOME/.config/coding_agents_env}/notify-debug.log`，
  不需要 `~/.claude` 目录。

`send.sh` 也会把同名的环境变量当作开关。Copilot CLI 会把自己的 `COPILOT_HOME`、
`COPILOT_ALLOW_ALL` 等变量传给 hook；对照过它文档里列出的变量，和上面这些键
没有重名。

Copilot 不读个人的 `~/.claude/settings.json`，本仓库给 Claude Code 装的 hook
不会被它触发，不会重复通知。

## 限制

- **Windows 没有在真实安装上验证。** `exec` 加 `args` 的写法在 macOS 上实测
  可用（stdin 和参数都能传到脚本），官方文档没有把它限定在某个系统；但
  `C:/...` 形式的路径在 Windows 版 Copilot 里是否被接受没有验证。hook 失败时
  Copilot 只记日志、继续运行，最坏情况是收不到通知。
- **与会阻止停止的 `agentStop` hook 共用时可能重复通知。** 别的 hook 返回
  `decision: "block"` 后 agent 继续，这一轮结束时会再次触发 `agentStop`；被动
  的通知 hook 无法知道哪一次是最终的。这种组合下可设
  `COPILOT_NOTIFY_ON_STOP=0`。
- **子 agent 的行为来自官方文档，没有实测。** 文档写明 `agentStop` 只在主
  agent 结束时触发，子 agent 走单独的 `subagentStop`（本仓库没有注册）。子
  agent 弹出审批框时是否触发 `notification` 没有验证；触发的话会照常通知。
- **等回复落盘依赖一条没有写进文档的记录。** `events.jsonl` 里的 `hook.start`
  行是实测得到的。这一行的格式变了的话，每次回合结束会多等 1.5 秒，摘要可能
  为空，通知本身不受影响。
- **事件字段来自实测和官方文档。** 字段缺失时按主会话处理、不带摘要。
  `stopReason` 目前只有 `end_turn` 一个取值，其他值一律不通知。

## 隔离 dry-run

在仓库根目录执行，只用临时目录，不读本机配置和凭据，不会真发通知。预览
文本在 stderr。前三条分别输出回合结束、待审批、问题弹框的预览，后三条（子
agent、后台任务通知、非 `end_turn`）没有输出：

```bash
copilot_test_dir=$(mktemp -d)
printf 'NOTIFY_DEBUG=0\n' > "$copilot_test_dir/notify.env"
printf '%s\n' '{"type":"user.message","data":{"content":"hi"}}' \
  '{"type":"assistant.message","data":{"content":"测试摘要"}}' \
  '{"type":"hook.start","data":{"hookType":"agentStop","input":{"timestamp":1}}}' \
  > "$copilot_test_dir/events.jsonl"
env -i PATH="$PATH" HOME="$copilot_test_dir" CODING_AGENTS_ENV_DIR="$copilot_test_dir" \
  T="$copilot_test_dir/events.jsonl" \
  NOTIFY_DRY_RUN=1 NOTIFY_SKIP_WHEN_FOCUSED=0 bash <<'COPILOT_TEST'
  printf '%s' '{"timestamp":1,"cwd":"/tmp/demo","stopReason":"end_turn","transcriptPath":"'"$T"'"}' | bash copilot/hooks/notify.sh agentStop
  printf '%s' '{"cwd":"/tmp/demo","notification_type":"permission_prompt"}' | bash copilot/hooks/notify.sh notification
  printf '%s' '{"cwd":"/tmp/demo","notification_type":"elicitation_dialog"}' | bash copilot/hooks/notify.sh notification
  printf '%s' '{"timestamp":1,"cwd":"/tmp/demo","stopReason":"end_turn","agentId":"child","transcriptPath":"'"$T"'"}' | bash copilot/hooks/notify.sh agentStop
  printf '%s' '{"cwd":"/tmp/demo","notification_type":"shell_completed"}' | bash copilot/hooks/notify.sh notification
  printf '%s' '{"timestamp":1,"cwd":"/tmp/demo","stopReason":"error"}' | bash copilot/hooks/notify.sh agentStop
COPILOT_TEST
rm -f "$copilot_test_dir/notify.env" "$copilot_test_dir/events.jsonl"
rmdir "$copilot_test_dir"
```

dry-run 只验证适配和消息生成，不等于实际渠道送达。
