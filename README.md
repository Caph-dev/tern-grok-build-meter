# Grok Meter

在 [Tern](https://github.com/stencil-hq/tern) 状态栏显示通过 [Oh My Pi (OMP)](https://github.com/can1357/oh-my-pi) 获取的订阅用量和重置倒计时。不依赖 Grok CLI。

- **Grok 订阅**：优先读取 `xai-oauth` 的周总额，其次是月总额。`10%  4d17h` 表示本周期已用 10%，还有 4 天 17 小时重置。Grok Bot、Grok Build 等产品消耗属于总额，不重复相加，仅显示本周报告中有消耗的产品。
- **旧版兼容**：没有可用的 Grok 订阅报告时，查询 `cursor` 通道的周额度。保留原插件 ID `grok-build-meter`。
- **订阅计划**：优先显示 OMP 提供的等级。若 `xai-oauth` 报告没有等级，插件会自动向 Grok 查询。查询失败不影响额度显示；可点击「订阅计划」前往 [Grok 账单页](https://grok.com/dashboard/billing)，核对网页和卡片是否为同一账号。
- **xAI API**：`xai` 的 API Key 不等于订阅登录。即使账号已合并也不对两个通道的额度求和。每个通道只接受一个有效账号，卡片标明实际来源。

<img src="./screenshot.png" alt="Grok Meter 展开的周额度、缓存命中率、估算费用和最近 7 天用量" width="311">

## 安装

需要 Tern、Git、Python 3.9+（Windows 使用 `python.exe`，其他平台使用 `python3`）和 OMP。插件优先使用 Windows 和 macOS 上 Tern 管理的 OMP，否则从 `PATH` 查找 `omp`。

1. 在 OMP 登录 Grok Build 或 Grok。按登录通道检查订阅，不需要两个都登录：

   ```sh
   omp usage --provider cursor --redact
   omp usage --provider xai-oauth --redact
   ```

   只在 Grok CLI 登录并不足够。若 OMP 提示凭据已停用，请重新授权对应通道。

2. 安装插件：

   ```sh
   tern plugin install https://github.com/Caph-dev/tern-grok-build-meter.git
   ```

3. 在 Tern 状态栏编辑器中添加 **Grok Meter**，点击组件查看卡片。每分钟自动更新，也可以点「刷新」。

## 统计口径

- **订阅额度**来自 `cursor:usd:individual-auto` 周窗口、`xai-oauth:credits:1w` 或 `xai-oauth:included:1mo`。箭头表示当前平均消耗速度相对剩余可用速度的偏差：`↑` 偏快，`↓` 偏慢。
- **本周期 Token** 来自本机 `~/.omp/agent/sessions`，只统计卡片所示通道的助手回复和后台调用（`cursor` 仅统计 `cursor-agent`）。不按模型名过滤，不合并通道。带账号标识的记录只统计当前账号；没有标识的记录无法区分历史账号。
- **缓存命中率**按缓存读取量占缓存读取与非缓存输入总量的比例计算。
- **估算费用**汇总 OMP 记录的模型费用，不等于订阅实际扣款。部分调用缺价时仅显示已知金额的下限。
- **最近 7 天**按本地自然日统计，包含今天，不一定与本周额度的起止时间重合。

账号额度包含本机之外的使用。若额度已消耗但本周期 Token 为零，先确认该周期内有本机 OMP 调用，而不是仅在其他客户端使用了订阅。

## 排查与更新

用 `tern plugin list` 检查插件状态。若提示未获取额度，按上面的命令检查对应通道的订阅窗口和重置时间。卡片可能包含完整邮箱，请勿直接公开分享。

```sh
tern plugin install https://github.com/Caph-dev/tern-grok-build-meter.git --force
```

## 订阅查询与隐私

多个窗口或插件重载同时查询时，只执行一次查询。自动刷新可复用 15 秒内的用量结果，点击「刷新」可跳过。状态栏另存本周期最近一次成功的额度比例、颜色和重置时间，重载时先显示额度，再后台刷新。查询失败时标记旧数据，退出登录或周期结束后不复用。缓存不保存邮箱。

插件通过 `omp token xai-oauth --list` 将用量账号与登录列表匹配。唯一匹配时，通过 `omp token xai-oauth --account` 读取该账号的访问令牌，仅用于 HTTPS 请求 `https://cli-chat-proxy.grok.com/v1/settings`，不跟随重定向。只取 `subscription_tier_display`，不根据用量推测套餐。此接口由 Grok CLI 使用，可能变更。

插件使用 Python 标准库，在 Tern 数据目录缓存统计索引和按账号区分的计划名称、查询时间。成功缓存 6 小时，失败后等待 10 分钟再尝试。手动刷新额度不会绕过计划缓存。不保存令牌、设置原文、邮箱或对话正文。

[查看其他 Tern 插件](https://github.com/Caph-dev/tern-plugins)
