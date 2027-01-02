local snapshot, problem
local busy = false
local function restore()
    local data = tern.json.decode(tern.fs.read(tern.plugin.data .. "/display.json", 1024))
    local minutes = math.ceil((data.resetAt / 1000 - os.time()) / 60)
    if minutes <= 0 or type(data.used) ~= "number" or type(data.percent) ~= "string" then return end
    local left = if minutes >= 1440 then `{math.floor(minutes / 1440)}d{math.floor(minutes / 60) % 24}h`
        elseif minutes >= 60 then `{math.floor(minutes / 60)}h{minutes % 60}m` else `{minutes}m`
    return {summary = data.percent .. "  " .. left, used = data.used, tone = data.tone, resetAt = data.resetAt}
end
local restored, preview = pcall(restore)
if not restored then preview = nil end

local function card()
    local s = snapshot
    local rows = {}
    local function add(row) table.insert(rows, row) end
    local sync = {
        id = "sync", text = busy and "更新中…" or (s and s.updated or "未更新"),
        actions = not busy and {{id = "refresh", label = "刷新"}} or nil,
    }
    if s then add({id = "identity", text = s.account}) end
    if problem then add({id = "problem", text = problem, tone = "error"}) end
    if not s then
        add(sync)
        return rows
    end
    add({id = "source", label = "订阅计划", text = s.plan ~= "" and `{s.plan} ↗` or "前往查看 ↗",
        href = "https://grok.com/dashboard/billing"})
    add({id = "weekly", label = s.period, text = "", chart = {
        kind = "bars", min = 0, max = 1,
        series = {{value = s.used, title = `额度已用 {s.percent}`}},
        marks = {{value = s.elapsed, title = string.format("本周期时间已过 %.1f%%", s.elapsed * 100)}},
    }})
    add({id = "period", label = `·  {s.percent}  ·  {s.reset}  ·`, text = ""})
    local arrow, rate = s.pace:match("^(%S+) (.+)$")
    add({id = "pace", label = arrow, text = rate or s.pace, tone = s.paceTone})

    for i, product in ipairs(s.products) do
        add({id = `product-{i}`, label = product.name, text = product.percent})
    end
    local t = s.tokens
    if not t then
        add({id = "problem", text = "未能读取 OMP 会话记录", tone = "warn"})
        add(sync)
        return rows
    end
    add({id = "tokens", heading = true, text = `本机 Token · {s.provider}`})
    add({id = "total", label = t.total, text = `{t.calls} 次模型调用`})
    add({id = "input", label = "非缓存输入", text = t.input})
    add({id = "output", label = "输出", text = t.output})
    add({id = "read", label = "缓存读取", text = t.read})
    if t.write ~= "0" then add({id = "write", label = "缓存写入", text = t.write}) end
    add({id = "hit-rate", label = "缓存命中率", text = t.hitRate})
    add({id = "estimate", label = "估算费用", text = t.estimate})
    if t.incomplete then add({id = "incomplete", text = "部分 OMP 记录未能读取", tone = "warn"}) end
    add({id = "recent", heading = true, text = "最近 7 天", label = `{t.recent} Token`,
        chart = {kind = "bars", min = 0, series = t.days}})
    for i, day in ipairs(t.days) do
        add({id = `day-{i}`, label = day.label, text = ""})
    end
    add({id = "today", label = "今日消耗", text = `{t.today} Token`})
    add(sync)
    return rows
end

tern.chrome.widget("quota", {
    name = "Grok Meter",
    description = "Grok 订阅额度、重置倒计时、产品消耗和本机 Token 用量",
    icon = "provider-xai-oauth",
    styles = {"bar"},
    render = function()
        local s = snapshot or preview
        if s and s.resetAt and s.resetAt <= os.time() * 1000 then
            snapshot, preview, s = nil, nil, nil
        end
        return {
            text = s and ((problem and "旧数据 · " or "") .. s.summary) or (problem and "未连接" or "读取中…"),
            value = s and s.used, tone = problem and "warn" or (s and s.tone), card = card(),
        }
    end,
})

local function update(manual)
    if busy then return end
    busy = true
    pcall(tern.kv.set, "lastQuery", tern.now())
    tern.chrome.refresh()
    local function finish(data)
        busy = false
        problem = data.error
        if data.signedOut then snapshot, preview = nil, nil end
        if not problem then snapshot, preview = data, nil end
        tern.chrome.refresh()
    end
    local function failed()
        finish({error = "读取失败，请检查 OMP 和 Python 3"})
    end
    local args = {tern.runtime.os == "windows" and "python.exe" or "python3", "-I", "-B", "-X", "utf8", "meter.py"}
    if manual then table.insert(args, "refresh") end
    local started = pcall(tern.process.run, args, {timeout_ms = 40000}, function(r)
        if r.status ~= 0 then failed() return end
        local ok, data = pcall(tern.json.decode, r.stdout)
        if not ok or type(data) ~= "table" then failed() return end
        if data.pending then
            tern.timer(5000, function() busy = false; update() end)
            return
        end
        finish(data)
    end)
    if not started then failed() end
end

tern.on("widget_action", function(ev)
    if ev.widget == "quota" and ev.row == "sync" and ev.act == "refresh" then
        update(true)
        return true
    end
end)

local function poll()
    update()
    tern.timer(60000, poll)
end
-- A reload discards timers, but the previous VM's child keeps running.
-- Throttle launches across VMs; Python owns the actual cross-process lock.
local ok, last = pcall(tern.kv.get, "lastQuery")
local age = ok and type(last) == "number" and tern.now() - last or math.huge
if age >= 0 and age < 15000 then
    local read, data = pcall(function()
        local entry = tern.json.decode(tern.fs.read(tern.plugin.data .. "/refresh.lock", 262144))
        local now = os.time()
        if now + 1 >= entry.saved and now - entry.saved < 15 and entry.data.resetAt > now * 1000 then
            return entry.data
        end
    end)
    if read and data and not data.error then snapshot, preview = data, nil end
    tern.timer(snapshot and 60000 - age or 5000, poll)
else
    tern.timer(ok and 0 or 1500, poll)
end
