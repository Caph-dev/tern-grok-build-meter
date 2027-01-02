# Grok Build Meter

在 [Tern](https://github.com/stencil-hq/tern) 状态栏显示 Grok Build 周额度和重置倒计时。例如 `7.9%  4d17h` 表示本周已用 7.9%，还有 4 天 17 小时重置。

适用于通过 [Oh My Pi (OMP)](https://github.com/can1357/oh-my-pi) 的 `cursor` 提供方使用 Grok Build 订阅的用户。**不依赖 Grok CLI，也不读取其会话目录。**

<img src="./screenshot.png" alt="Grok Build Meter 展开的周额度、缓存命中率、估算费用和最近 7 天用量" width="311">

## 安装

需要 Tern、Git、Python 3.9+（Windows 使用 `python.exe`，其他平台使用 `python3`）和 OMP。插件优先使用 Windows 和 macOS 上 Tern 管理的 OMP，否则从 `PATH` 查找 `omp`。

1. 在 OMP 登录对应的 Cursor 账号，检查订阅：

   ```sh
   omp usage --provider cursor --redact
   ```

   需要一个账号的周额度和重置时间。只在 Grok CLI 登录并不足够。

2. 安装插件：

   ```sh
   tern plugin install https://github.com/Caph-dev/tern-grok-build-meter.git
   ```

3. 在 Tern 状态栏编辑器中添加 **Grok Build**，点击组件查看卡片。每分钟自动更新，也可以点「刷新」。

## 统计口径

- **周额度**来自 OMP 返回的 `cursor:usd:individual-auto` 周窗口。箭头表示当前平均消耗速度相对剩余可用速度的偏差：`↑` 偏快，`↓` 偏慢。
- **本周期 Token** 来自本机 `~/.omp/agent/sessions` 中 `cursor-agent` 的助手回复和后台调用，包含自动生成标题等任务，按提供方统计，不按模型名过滤。带账号标识的记录只统计当前账号；没有标识的记录无法区分历史账号。
- **缓存命中率**按缓存读取量占缓存读取与非缓存输入总量的比例计算。
- **估算费用**汇总 OMP 记录的模型费用，不等于订阅实际扣款。部分调用缺价时仅显示已知金额的下限。
- **最近 7 天**按本地自然日统计，包含今天，不一定与本周额度的起止时间重合。

账号额度包含本机之外的使用。若额度已消耗但本周期 Token 为零，先确认该周期内有本机 OMP 调用，而不是仅在其他客户端使用了订阅。

## 排查与更新

用 `tern plugin list` 检查插件状态。若提示未获取周额度，检查 `omp usage --provider cursor --json --no-extensions` 的报告中是否有上述周窗口。该输出和卡片都可能包含完整邮箱，请勿直接公开分享。

```sh
tern plugin install https://github.com/Caph-dev/tern-grok-build-meter.git --force
```

插件使用 Python 标准库，在 Tern 数据目录缓存统计索引，不保存对话正文。

[查看其他 Tern 插件](https://github.com/Caph-dev/tern-plugins)
