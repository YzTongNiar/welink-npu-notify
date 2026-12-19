<p align="center">
  <img src="plugins/welink-npu-notify/skills/notify-npu-conflict/assets/icon.png" width="112" height="112" alt="芯片上的消息气泡与提醒红点">
</p>

<h1 align="center">WeLink 预约冲突通知</h1>

在 Codex 里检查 Ascend 101 / 103 的 NPU 预约。发现他人占用已生效的预约卡时，插件核实进程归属，再按你的指令通过 `welink-cli` 发送单聊提醒。

## 用法

**只预览**　“检查我在 101 和 103 上的预约冲突，先给我看通知内容。”

**发通知**　“如果我的 103 预约卡被别人占用，核实后用 WeLink 通知实际使用人。”

插件会排除本人和共同使用人。发送前再次核对预约、卡号、进程启动时间和收件人工号。归属不明时暂停发送，需由操作者或管理员确认。同一预约、节点和收件人最多尝试一次。

每条消息均标注“本消息由 Codex 使用 welink-cli 自动发送”。插件不读取聊天记录，不终止进程，也不停止容器。

## 安装

需要 Windows、Python 3.11+、支持插件的 Codex CLI、已登录的 WeLink CLI，以及可用的 Ascend Monitor 本地隧道和两台主机的 SSH 只读查询权限。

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
