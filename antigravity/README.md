# antigravity — Google Antigravity

支持 Antigravity CLI（`agy`）的回合结束通知、待审批通知和两行状态栏。Stop hook
写在全局 `~/.gemini/config/hooks.json`，这个文件由 CLI、桌面 App 和 IDE 共用；
状态栏和待审批通知只在 CLI 里有。Windows 暂不支持，见[限制](#限制)。

## 通知：`hooks/notify.sh`

适配层只把事件翻译成 [`lib/send.sh`](../lib/README.md) 的调用；开关、文案、
前台静音和 Telegram / Discord / macOS 桌面推送都在共用内核里。

| 事件 | 来源 | `send.sh` kind | 说明 |
|---|---|---|---|
| 主会话 `Stop`，`terminationReason=NO_TOOL_CALL` | Antigravity 的 Stop hook | `stop` | 摘要取自会话记录 |
| 工具审批框弹出 | 状态栏脚本，见下文 | `permission` | 每次弹出只发一条 |
| 其他 `terminationReason`（`ERROR`、`MAX_INVOCATIONS` 等） | Stop hook | 不推送 | 不是模型自己结束的回合 |
| 子 agent 的 `Stop` | Stop hook | 不推送 | `conversationId` 与 `rootConversationId` 不同即为子 agent |

Antigravity 没有等输入（idle）事件，`NOTIFY_ON_IDLE` 对它不起作用。用户按 Esc
中断或用 `/exit` 退出时不触发 Stop，不会误报完成。`agy -p` 单次模式同样触发
Stop，会照常推送。

### 摘要从哪来

Stop 的负载里没有最后一条回复，只有 `transcriptPath`。适配层读这个文件末尾
最多 2 MB，取最后一条 `USER_INPUT` 之后、最后一条有正文的 `PLANNER_RESPONSE`。
本回合没有正文时不带摘要，不会拿上一回合的回复顶替。文件缺失或读不了时仍然
通知，只是没有摘要。

### hook 的输出

Antigravity 把 hook 的 stdout 当作 JSON 结果读。本脚本对 Stop 固定输出 `{}`，
不返回 `continue`，不改变停止流程。`NOTIFY_DRY_RUN=1` 时 `send.sh` 的预览文本
改走 stderr，stdout 仍然只有 `{}`。

hook 是同步执行的，Antigravity 会等它退出。终端在前台时前台静音直接跳过推送，
不联网；人不在时才会多等一次推送的时间。

本仓库只注册 `Stop`。不要把这个脚本挂到 `PreToolUse` 上：那里返回 `{}` 会让
工具调用被拒绝。

### 待审批通知为什么由状态栏发出

Antigravity 的 hook 事件只有 `SessionStart`、`PreToolUse`、`PostToolUse`、
`PreInvocation`、`PostInvocation`、`Stop`。审批框弹出时没有任何 hook 触发；
`PreToolUse` 在审批框之前执行，无法知道后面会不会弹框。唯一能看到审批框的是
状态栏负载里的 `tool_confirmation_pending`。

所以 `statusline/statusline.sh` 在这个字段第一次变成 `true` 时，在后台启动
`hooks/notify.sh` 并传入一个自造的 `PermissionPending` 事件。状态栏只负责发现
事件，通知仍然只从适配层进入共用内核。

- **去重**：每个会话一个标记文件，放在
  `${TMPDIR:-/tmp}/coding_agents_env-antigravity-<uid>/<会话 id>.pending`。审批框
  出现时创建并发一条，审批框消失时删除。审批框开着的这段时间状态栏会反复
  重跑，只有第一次发。
- **后台发送**：CLI 会强杀运行超过 5 秒的状态栏脚本，推送可能超过这个时间，
  所以通知进程与状态栏脚本分离，输出不接回 CLI。
- **前台静音**：`send.sh` 靠自己的祖先进程链判断终端是否聚焦。分离后的进程
  是孤儿，链在 pid 1 处断掉，所以状态栏脚本把一个仍在运行的祖先进程号放进
  `NOTIFY_FOCUS_PID` 传给它。

依赖这条路径的后果：状态栏被关掉（`/statusline off`）或换成别的脚本时，
待审批通知不会触发；回合结束通知不受影响。

## 状态栏：`statusline/statusline.sh`

挂在 `~/.gemini/antigravity-cli/settings.json` 的 `statusLine` 上。CLI 每次状态
变化都把会话状态以 JSON 写到脚本的 stdin（最多 300 ms 一次），把 stdout 画在
提示框下方。

```
Gemini 4 Carbon (High) | coding_agents_env | git:main
ctx ████░░░░░░ 42% | session:6% | weekly:44%
```

| 段 | 来源 | 缺失时 |
|---|---|---|
| 模型 | `model.display_name`，否则 `model.id` | 不显示 |
| effort | `model.effort` | 模型名里已经带 `(High)` 这类后缀时不重复，否则写成 `(effort:high)` |
| 目录 | `workspace.current_dir`，否则 `cwd`，只取目录名 | 不显示 |
| 分支 | 从目录向上找 `.git`，直接读 `HEAD` | 不显示。链接 worktree 写成 `git:分支@名字`，游离 HEAD 显示 7 位提交号 |
| context | `context_window.used_percentage` | 整段隐藏。`0` 会显示 |
| 配额 | `quota` 各桶的 `remaining_fraction`，显示**已用**百分比 | 不显示 |

负载里只有 `vcs.type`，没有分支名。脚本不启动 `git`，用 bash 内建命令读
`.git/HEAD`：状态栏在回合进行中会连续重跑。`vcs.type` 是 `jj` 或 `hg` 时不读。

配额桶的名字是 `<家族>-<窗口>`，例如 `gemini-5h`、`gemini-weekly`、`3p-5h`、
`3p-weekly`。当前模型名里带 `gemini` 时显示 `gemini-` 开头的桶，否则显示
`3p-` 开头的，并去掉前缀。没有匹配的桶时显示全部桶和完整名字。窗口是若干
小时的桶（现在是 `5h`）显示成 `session`，和本仓库 Claude 状态栏的叫法一致；
各桶之间用 ` | ` 隔开。显示的是已用量，也和 Claude 状态栏一致；CLI 自带的
指示器显示的是剩余量。

进度条 10 格，低于 60% 绿，60% 到 80% 黄，80% 起红。没有可显示的字段时不
输出。不显示费用、账号和订阅档位，不读 `notify.env`，不联网。

自定义 `statusLine` 会替换 CLI 自带的状态栏，`usageIndicators` 里的 `quota` 和
`reset` 随之隐藏；想两个都看，在 `statusLine` 里加 `"stack_with_default": true`，
重装会保留这个键。

## 部署逻辑（`install.sh`）

```bash
bash install.sh antigravity   # 只安装 Antigravity
bash install.sh               # 自动检测已安装的 agent
```

自动检测看 `~/.gemini/antigravity-cli`、`~/.gemini/antigravity`、
`~/.gemini/antigravity-ide` 或 PATH 里的 `agy`。只有 `~/.gemini` 不算：Gemini CLI
也用这个目录。

`antigravity/install.sh` 做两件事：

- 在 `~/.gemini/config/hooks.json` 写入具名 hook `coding_agents_env`，里面只有
  一条 `Stop`，命令是仓库里 `antigravity/hooks/notify.sh` 的绝对路径。这个文件的
  顶层键就是 hook 名，其他名字的 hook 原样保留。用 `/hooks` 把本 hook 关掉后
  写下的 `"enabled": false` 重装时保留。
- 找到 CLI（`~/.gemini/antigravity-cli` 存在，或 PATH 里有 `agy`）时，在
  `settings.json` 的 `statusLine` 写入 `type` 和 `command`。`padding`、`enabled`、
  `stack_with_default` 和 `settings.json` 里的其他键保留。原来的 `command` 不是
  本仓库脚本时，在 stderr 提示已接管。`enabled` 为 `false` 时保持关闭并提示
  待审批通知不会触发。

两个文件先都读一遍再写。任何一个不是单个 JSON 对象（数组、带注释、语法错误）
时安装失败，两个文件都不改。空文件按 `{}` 处理。已有文件原地写入，权限和
软链都保留；内容没变就不写。

代码不拷贝，脚本更新随 `git pull` 生效；仓库移动位置后重跑安装。hook 和
`statusLine` 在新开的 Antigravity 会话里生效，CLI 里可以用 `/hooks` 查看。

## 配置

密钥和开关只放在 `~/.config/coding_agents_env/notify.env`。

- `ANTIGRAVITY_NOTIFY_ON_STOP`、`ANTIGRAVITY_NOTIFY_ON_PERMISSION`：分别控制
  回合结束和待审批；未设置时继承公共 `NOTIFY_ON_STOP` / `NOTIFY_ON_PERMISSION`。
- 渠道、桌面通知、前台静音同样支持 `ANTIGRAVITY_` 前缀，例如
  `ANTIGRAVITY_DISCORD_WEBHOOK_URL`、`ANTIGRAVITY_DESKTOP_NOTIFY`。Telegram
  的 token 和 chat_id 要成对覆盖，规则见[共用内核](../lib/README.md)。
- `ANTIGRAVITY_NOTIFY_DEBUG=1`（或公共 `NOTIFY_DEBUG=1`）时，日志写入
  `${CODING_AGENTS_ENV_DIR:-$HOME/.config/coding_agents_env}/notify-debug.log`，
  不需要 `~/.claude` 目录。

CLI 自带的 `"notifications": true`（响铃加本机桌面通知）与本仓库的通知互不
影响，可以同时开。

## 限制

- **Windows 暂不支持。** Antigravity 在 Windows 上用 `cmd /c` 执行 hook 和状态栏
  命令，这种写法没有在真实安装上验证过。`install.sh` 在 Git Bash 下只打印一行
  提示并以 0 退出，不改任何文件，也不影响其他 agent 的安装。
- **与会阻止停止的 Stop hook 共用时可能重复通知。** 别的 Stop hook 返回
  `continue` 后，同一回合会再次触发 Stop；被动的通知 hook 无法知道哪一次是
  最终的。这种组合下可设 `ANTIGRAVITY_NOTIFY_ON_STOP=0`。
- **子 agent 的审批框未验证。** `tool_confirmation_pending` 在主会话的审批框上
  实测可用；子 agent 等待审批时这个字段是否为 `true` 没有验证过。
- **桌面 App 和 IDE 没有实测。** 官方文档写明它们读同一个全局 `hooks.json`，
  回合结束通知应当同样生效；待审批通知依赖 CLI 的状态栏，在这两个界面里没有。
- **事件字段来自实测和官方文档。** `rootConversationId` 没有写进官方文档，
  hook 里的 `transcriptPath` 实际指向 `transcript_full.jsonl`。字段缺失时按主会话
  处理、不带摘要，不会因此漏掉通知。

## 隔离 dry-run

在仓库根目录执行，只用临时目录，不读本机配置和凭据，不会真发通知。前两条
分别输出回合结束和待审批的预览，后两条（子 agent、出错结束）只输出 `{}`：

```bash
agy_test_dir=$(mktemp -d)
printf 'NOTIFY_DEBUG=0\n' > "$agy_test_dir/notify.env"
printf '%s\n' '{"type":"USER_INPUT","content":"hi"}' \
  '{"type":"PLANNER_RESPONSE","content":"测试摘要"}' > "$agy_test_dir/transcript.jsonl"
env -i PATH="$PATH" HOME="$agy_test_dir" CODING_AGENTS_ENV_DIR="$agy_test_dir" \
  T="$agy_test_dir/transcript.jsonl" \
  NOTIFY_DRY_RUN=1 NOTIFY_SKIP_WHEN_FOCUSED=0 bash <<'AGY_TEST'
  printf '%s' '{"hookEventName":"Stop","cwd":"/tmp/demo","terminationReason":"NO_TOOL_CALL","conversationId":"a","rootConversationId":"a","transcriptPath":"'"$T"'"}' | bash antigravity/hooks/notify.sh
  printf '%s' '{"hookEventName":"PermissionPending","cwd":"/tmp/demo"}' | bash antigravity/hooks/notify.sh
  printf '%s' '{"hookEventName":"Stop","cwd":"/tmp/demo","terminationReason":"NO_TOOL_CALL","conversationId":"child","rootConversationId":"a"}' | bash antigravity/hooks/notify.sh
  printf '%s' '{"hookEventName":"Stop","cwd":"/tmp/demo","terminationReason":"ERROR","conversationId":"a","rootConversationId":"a"}' | bash antigravity/hooks/notify.sh
AGY_TEST
rm -f "$agy_test_dir/notify.env" "$agy_test_dir/transcript.jsonl"
rmdir "$agy_test_dir"
```

状态栏冒烟：

```bash
echo '{"model":{"display_name":"Gemini 4 Carbon (High)","effort":"high"},"workspace":{"current_dir":"'$PWD'"},"context_window":{"used_percentage":42},"quota":{"gemini-5h":{"remaining_fraction":0.94},"gemini-weekly":{"remaining_fraction":0.56}},"vcs":{"type":"git"}}' | bash antigravity/statusline/statusline.sh
```

dry-run 只验证适配和消息生成，不等于实际渠道送达。
