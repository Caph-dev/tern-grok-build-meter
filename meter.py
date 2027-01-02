"""Read OMP usage and optionally resolve the matching Grok subscription name."""
import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path


MANAGED = (Path(os.environ['LOCALAPPDATA']) / 'Tern/omp/bin/omp.exe' if os.name == 'nt'
           else Path.home() / 'Library/Application Support/Tern/omp/bin/omp')
OMP = str(MANAGED) if MANAGED.is_file() else 'omp'
SESSIONS = Path.home() / '.omp/agent/sessions'
# Ordered by preference. Product percentages are not additional quotas.
POOLS = {
    'xai-oauth': {'xai-oauth:credits:1w': '1w', 'xai-oauth:included:1mo': '1mo'},
    'cursor': {'cursor:usd:individual-auto': 'weekly'},
}
PRODUCTS = {'grokbot': 'Grok Bot', 'grokbuild': 'Grok Build', 'grok': 'Grok', 'api': 'API'}


def usage(provider):
    result = subprocess.run([OMP, 'usage', '--provider', provider, '--json', '--no-extensions'],
                            capture_output=True, timeout=12, check=True)
    return json.loads(result.stdout)


def account_position(accounts, meta):
    # `omp token --account` takes a one-based position, not the usage credential ID.
    email = (meta.get('email') or '').casefold()
    matches = []
    for line in accounts.splitlines():
        position, _, label = line.partition('. ')
        if position.isdecimal() and label and (label.casefold() == email or label == meta.get('accountId')):
            matches.append(position)
    return matches[0] if len(matches) == 1 else None


def fetch_plan(meta):
    def omp_token(*args):
        return subprocess.run([OMP, 'token', 'xai-oauth', *args], timeout=3, check=True,
                              stdin=subprocess.DEVNULL, capture_output=True).stdout.decode().strip()

    position = account_position(omp_token('--list'), meta)
    if not position:
        return ''
    token = omp_token('--account', position)
    if not token or not token.isascii() or not token.isprintable() or ' ' in token:
        return ''
    # Never follow redirects or put the bearer in a URL, command line or log.
    with closing(http.client.HTTPSConnection('cli-chat-proxy.grok.com', timeout=4)) as conn:
        conn.request('GET', '/v1/settings', headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
            'x-xai-token-auth': 'xai-grok-cli',
        })
        response = conn.getresponse()
        if response.status != 200:
            return ''
        settings = json.loads(response.read(1024 * 1024))
    name = settings.get('subscription_tier_display') if isinstance(settings, dict) else None
    return name.strip() if isinstance(name, str) and name.isprintable() and len(name) <= 80 else ''


def subscription_plan(meta, cache, now):
    identity = meta.get('accountId') or meta.get('email')
    if not identity or meta.get('credentialId') is None:
        return ''
    key = hashlib.sha256(f"{meta['credentialId']}:{identity}".encode()).digest()
    with closing(sqlite3.connect(cache, timeout=1)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS grok_plan (account BLOB PRIMARY KEY, name TEXT, checked INTEGER)')
        row = db.execute('SELECT name, checked FROM grok_plan WHERE account=?', (key,)).fetchone()
        if row:
            name, checked = row
            lifetime = 6 * 3600 if name else 600
            if 0 <= now - checked < lifetime * 1000:
                return name
        try:
            name = fetch_plan(meta)
        except (OSError, subprocess.SubprocessError, ValueError, http.client.HTTPException):
            name = ''
        db.execute('INSERT OR REPLACE INTO grok_plan VALUES (?,?,?)', (key, name, now))
        return name


def compact(count):
    for suffix in ('', 'K', 'M', 'B', 'T'):
        if count < 999.995 or suffix == 'T':
            return f'{count:.2f}'.rstrip('0').rstrip('.') + suffix
        count /= 1000


def record(entry, since, provider, credential):
    background = entry.get('type') == 'model_usage'
    if background:
        call = entry
    elif entry.get('type') == 'message' and entry['message'].get('role') == 'assistant':
        call = entry['message']
    else:
        return None
    if call.get('provider') != provider or (provider == 'cursor' and call.get('api') != 'cursor-agent'):
        return None
    # OMP's off-transcript calls (titles, predictions, etc.) usually have no credentialId.
    if call.get('credentialId') not in (None, credential):
        return None
    u = call.get('usage')
    if not u or not u.get('totalTokens'):
        return None
    ts = call['timestamp']
    if background:
        ts = int(datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp() * 1000)
    if ts < since:
        return None
    return (call.get('responseId') or entry['id'], ts, u['totalTokens'],
            u['input'], u['output'], u.get('cacheRead', 0), u.get('cacheWrite', 0),
            (u.get('cost') or {}).get('total'))


def index_file(db, path, since, provider, credential):
    stat = path.stat()
    if stat.st_mtime_ns // 1000000 < since:
        return
    key = stat.st_dev, stat.st_ino
    row = db.execute('SELECT pos, modified FROM files WHERE dev=? AND ino=?', key).fetchone()
    if row == (stat.st_size, stat.st_mtime_ns):
        return
    pos = row[0] if row and row[0] < stat.st_size else 0
    marker = provider.encode()
    with path.open('rb') as source:
        source.seek(pos)
        for line in source:
            if not line.endswith(b'\n'):
                break
            pos += len(line)
            if marker not in line or b'"usage"' not in line:
                continue
            item = record(json.loads(line), since, provider, credential)
            if item:
                # A fork may copy every entry. Short OMP entry IDs are only unique per session.
                db.execute('''INSERT OR IGNORE INTO counts (id, ts, total, input, output, read, write, usd)
                              VALUES (?,?,?,?,?,?,?,?)''', item)
    db.execute('INSERT OR REPLACE INTO files VALUES (?,?,?,?)', (*key, pos, stat.st_mtime_ns))


def local_usage(root, cache, start, now, provider, credential):
    if not root.is_dir():
        return None
    first = datetime.fromtimestamp(now / 1000).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    since = min(start, int(first.timestamp() * 1000))
    days = []
    incomplete = False
    # The derived index stores counters and file offsets, never conversation text or logins.
    with closing(sqlite3.connect(cache)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS period (since, credential)')
        db.execute('CREATE TABLE IF NOT EXISTS files (dev, ino, pos, modified, PRIMARY KEY(dev,ino))')
        db.execute('''CREATE TABLE IF NOT EXISTS counts (
            id TEXT, ts INTEGER, total, input, output, read, write, usd REAL,
            PRIMARY KEY(ts,id))''')
        db.execute('BEGIN IMMEDIATE')
        period = db.execute('SELECT since, credential FROM period').fetchone()
        account = f'{provider}:{credential}'
        if period != (since, account):
            if not period or period[0] > since or period[1] != account:
                db.execute('DELETE FROM files')
                db.execute('DELETE FROM counts')
            else:
                db.execute('DELETE FROM counts WHERE ts < ?', (since,))
            db.execute('DELETE FROM period')
            db.execute('INSERT INTO period VALUES (?,?)', (since, account))
        for path in root.rglob('*.jsonl'):
            if path.is_symlink():
                continue
            try:
                index_file(db, path, since, provider, credential)
            except (OSError, ValueError, KeyError, TypeError):
                incomplete = True
        values = db.execute('''SELECT SUM(total), SUM(input), SUM(output), SUM(read), SUM(write),
                               COUNT(*), COUNT(usd), TOTAL(usd) FROM counts
                               WHERE ts BETWEEN ? AND ?''', (start, now)).fetchone()
        for i in range(7):
            day = first + timedelta(days=i)
            lo = int(day.timestamp() * 1000)
            hi = now + 1 if i == 6 else int((day + timedelta(days=1)).timestamp() * 1000)
            count, = db.execute('SELECT COALESCE(SUM(total),0) FROM counts WHERE ts>=? AND ts<?',
                                (lo, hi)).fetchone()
            days.append(dict(label='今' if i == 6 else '一二三四五六日'[day.weekday()],
                             title=f'{day:%m/%d} · {count:,} Token', value=count,
                             tone='accent' if i == 6 else 'muted'))
    total, inputs, outputs, reads, writes, calls, priced, usd = (v or 0 for v in values)
    cost = f'${usd:,.2f}'
    if priced < calls:
        cost = f'≥{cost}（部分缺价）' if priced else '缺价'
    return dict(total=compact(total), calls=f'{calls:,}', input=compact(inputs), output=compact(outputs),
                read=compact(reads), write=compact(writes), estimate=cost,
                hitRate=f'{reads / (inputs + reads):.2%}' if inputs + reads else '—', days=days,
                today=compact(days[-1]['value']), recent=compact(sum(d['value'] for d in days)),
                incomplete=incomplete)


def countdown(ms):
    minutes = (ms + 59999) // 60000
    if minutes >= 1440:
        return f'{minutes // 1440}d{minutes // 60 % 24}h'
    if minutes >= 60:
        return f'{minutes // 60}h{minutes % 60}m'
    return f'{minutes}m'


def relative_pace(used, remaining, duration):
    if used >= 1:
        return '已用尽', 'error'
    if not 0 < remaining < duration:
        return '—', 'muted'
    delta = round(100 * (used * remaining / ((duration - remaining) * (1 - used)) - 1))
    if delta == 0:
        return '→ 0%', 'muted'
    if delta < 0:
        return f'↓ {-delta}%', 'ok'
    return (f'↑ {delta}%' if delta < 10000 else '↑ >9999%'), 'error'


def percent_text(fraction):
    return f'{fraction * 100:.1f}'.removesuffix('.0') + '%'


def snapshot(payload, now, provider):
    reports = [r for r in payload['reports'] if r['provider'] == provider]
    if len(reports) > 1:
        return dict(error=f'OMP 有多个 {provider} 账号，请先选择', signedOut=True)
    if not reports:
        if any(a['provider'] == provider for a in payload.get('accountsWithoutUsage', [])):
            return dict(error=f'{provider} 已登录，OMP 未提供额度', signedOut=True)
        if any(a['provider'] == provider for a in payload.get('disabledCredentials', [])):
            return dict(error=f'{provider} 授权已停用，请在 OMP 重新登录', signedOut=True)
        return None
    report = reports[0]
    limits = {limit['id']: limit for limit in report['limits']}
    for key, period in POOLS[provider].items():
        pool = limits.get(key)
        if not pool:
            continue
        window = pool.get('window') or {}
        end, duration = window.get('resetsAt'), window.get('durationMs')
        if window.get('id') == period and end and duration and end - duration <= now < end:
            break
    else:
        return dict(error=f'{provider} 未返回有效的订阅周期，请刷新', signedOut=True)
    start = end - duration
    meta = report.get('metadata') or {}
    used = pool['amount']['usedFraction']
    percent = percent_text(used)
    monthly = window['id'] == '1mo'
    products = []
    if period == '1w':
        for slug, name in PRODUCTS.items():
            item = limits.get(f'xai-oauth:product:{slug}:1w')
            if item and (item.get('window') or {}).get('resetsAt') == end:
                fraction = (item.get('amount') or {}).get('usedFraction')
                if isinstance(fraction, (int, float)) and fraction > 0:
                    products.append(dict(name=name, percent=percent_text(fraction)))
    plan = meta.get('planType')
    plan = plan.strip() if isinstance(plan, str) else ''
    directory = os.environ.get('TERN_PLUGIN_DATA')
    cache = Path(directory) / 'counts.sqlite' if directory else ':memory:'
    if not plan and provider == 'xai-oauth':
        try:
            plan = subscription_plan(meta, cache, now)
        except sqlite3.Error:
            plan = ''
    pace, tone = relative_pace(used, end - report['fetchedAt'], duration)
    tokens = None
    if meta.get('credentialId') is not None:
        try:
            tokens = local_usage(SESSIONS, cache, start, now, provider, meta['credentialId'])
        except (OSError, sqlite3.Error):
            pass
    return dict(account=meta.get('email') or 'Grok', used=min(used, 1), percent=percent,
                provider=provider, products=products, period='月' if monthly else '7d',
                elapsed=(now - start) / duration,
                plan=plan,
                reset=datetime.fromtimestamp(end / 1000).strftime('%m/%d %H:%M'),
                summary=f'{percent}  {countdown(end - now)}', pace=pace, paceTone=tone,
                updated=datetime.fromtimestamp(report['fetchedAt'] / 1000).strftime('%H:%M') + ' 更新',
                tone='error' if used >= .95 else 'warn' if used >= .8 else 'muted', tokens=tokens)


def main():
    problems = []
    transient = False
    for provider in POOLS:
        try:
            result = snapshot(usage(provider), time.time_ns() // 1000000, provider)
        except FileNotFoundError:
            return {'error': '未找到 OMP'}
        except subprocess.TimeoutExpired:
            transient = True
            problems.append(f'{provider} 读取超时')
        except (OSError, subprocess.CalledProcessError, ValueError, TypeError, KeyError):
            transient = True
            problems.append(f'请检查 omp usage --provider {provider}')
        else:
            if result is None:
                continue
            if not result.get('error'):
                return result
            problems.append(result['error'])
    return dict(error='；'.join(problems) or '请在 OMP 登录 Grok Build 或 Grok（xai-oauth）',
                signedOut=not transient)


if __name__ == '__main__':
    # Do not hold the plugin directory open during network calls on Windows.
    if os.name == 'nt' and os.environ.get('TERN_PLUGIN_DATA'):
        os.chdir(os.environ['TERN_PLUGIN_DATA'])
    print(json.dumps(main(), ensure_ascii=False))
