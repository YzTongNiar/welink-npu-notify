<p align="center">
  <img src="plugins/welink-npu-notify/skills/notify-npu-conflict/assets/icon.png" width="112" height="112" alt="芯片上的消息气泡与提醒红点">
</p>

<h1 align="center">资源池预约客户端 · WeLink 冲突通知</h1>

这是与 **Ascend 资源池预约客户端（Ascend Monitor）** 配合使用的 Codex 插件。预约已生效，但卡还被别人占用时，你可以在 Codex 里核查是谁在使用，并通过 WeLink 单聊提醒对方释放资源。

插件通过客户端的本地隧道读取预约和监控数据，再通过 SSH 只读核对卡上的进程。默认只预览，只有你明确要求发送时才调用 `welink-cli` 发信。

## 用法

**只预览**　“检查我在资源池里的有效预约，先给我看冲突卡号和通知内容。”

**发通知**　“如果我预约的 NPU 还被别人占用，核实后用 WeLink 通知实际使用人。”

插件会排除本人和共同使用人。发送前再次核对预约、卡号、进程启动时间和收件人工号。归属不明时暂停发送，需由操作者或管理员确认。同一预约、节点和收件人最多尝试一次。

每条消息均标注“本消息由 Codex 使用 welink-cli 自动发送”。插件不读取聊天记录，不终止进程，也不停止容器。

## 资源池兼容性

| 资源池 | 当前支持情况 |
| --- | --- |
| A3（101、103，每台 16 卡） | 已接入预约查询、进程核对和通知流程。实际发信尚未验证。 |
| A5（111、116，每台 8 卡） | 已通过客户端验证预约接口。插件尚未适配 A5，不能仅靠修改 IP 启用。 |

## 安装

先打开资源池客户端，确认能看到预约面板，并在使用期间保持连接。还需要 Windows、Python 3.11+、支持插件的 Codex CLI、已登录的 GitHub CLI 和 WeLink CLI，以及目标主机的 SSH 只读查询权限。

```powershell
gh repo clone YzTongNiar/welink-npu-notify
Set-Location welink-npu-notify
$dir = Join-Path $env:LOCALAPPDATA 'WelinkNpuNotify'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$config = Join-Path $dir 'config.json'
if (!(Test-Path $config)) { Copy-Item config.example.json $config }
notepad $config
codex plugin marketplace add .
codex plugin add welink-npu-notify@ascend-notify-local
```

按照 [配置示例](config.example.json) 填写本人工号、姓名和节点 IP，核对面板参数。无需直连的环境可将 `no_proxy` 设为 `[]`。配置和去重记录保存在本机，勿填写密码或令牌。

保留仓库目录，打开新的 Codex 会话即可使用。运行 `python -B -X utf8 -m unittest` 可离线测试，测试不会发信。
