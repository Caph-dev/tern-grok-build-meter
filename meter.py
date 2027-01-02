"""Read Grok Build's Cursor subscription and local usage from OMP only."""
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
PROVIDER = 'cursor'


def usage():
    result = subprocess.run([OMP, 'usage', '--provider', PROVIDER, '--json', '--no-extensions'],
                            capture_output=True, timeout=18, check=True)
    return json.loads(result.stdout)


def compact(count):
    for suffix in ('', 'K', 'M', 'B', 'T'):
        if count < 999.995 or suffix == 'T':
            return f'{count:.2f}'.rstrip('0').rstrip('.') + suffix
        count /= 1000


def record(entry, since, credential):
    background = entry.get('type') == 'model_usage'
    if background:
        call = entry
    elif entry.get('type') == 'message' and entry['message'].get('role') == 'assistant':
        call = entry['message']
    else:
        return None
    if call.get('provider') != PROVIDER or call.get('api') != 'cursor-agent':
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


def index_file(db, path, since, credential):
    stat = path.stat()
    if stat.st_mtime_ns // 1000000 < since:
        return
    key = stat.st_dev, stat.st_ino
    row = db.execute('SELECT pos, modified FROM files WHERE dev=? AND ino=?', key).fetchone()
    if row == (stat.st_size, stat.st_mtime_ns):
        return
    pos = row[0] if row and row[0] < stat.st_size else 0
    with path.open('rb') as source:
        source.seek(pos)
        for line in source:
            if not line.endswith(b'\n'):
                break
            pos += len(line)
            if b'cursor-agent' not in line or b'"usage"' not in line:
                continue
            item = record(json.loads(line), since, credential)
            if item:
                # A fork may copy every entry. Short OMP entry IDs are only unique per session.
                db.execute('''INSERT OR IGNORE INTO counts (id, ts, total, input, output, read, write, usd)
                              VALUES (?,?,?,?,?,?,?,?)''', item)
    db.execute('INSERT OR REPLACE INTO files VALUES (?,?,?,?)', (*key, pos, stat.st_mtime_ns))


def local_usage(root, cache, start, now, credential):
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
        if period != (since, credential):
            if not period or period[0] > since or period[1] != credential:
                db.execute('DELETE FROM files')
                db.execute('DELETE FROM counts')
            else:
                db.execute('DELETE FROM counts WHERE ts < ?', (since,))
            db.execute('DELETE FROM period')
            db.execute('INSERT INTO period VALUES (?,?)', (since, credential))
        for path in root.rglob('*.jsonl'):
            if path.is_symlink():
                continue
            try:
                index_file(db, path, since, credential)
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


def snapshot(payload, now):
    reports = [r for r in payload['reports'] if r['provider'] == PROVIDER]
    if len(reports) != 1:
        return {'error': '请在 OMP 登录 Cursor' if not reports else 'OMP 有多个 Cursor 账号，请先选择',
                'signedOut': True}
    report = reports[0]
    weekly = next((limit for limit in report['limits'] if limit['id'] == 'cursor:usd:individual-auto'
                   and limit.get('window', {}).get('id') == 'weekly'), None)
    if not weekly or not weekly['window'].get('resetsAt'):
        return {'error': 'OMP 未返回 Grok Build 周额度'}
    meta = report['metadata']
    end = weekly['window']['resetsAt']
    duration = weekly['window']['durationMs']
    start = end - duration
    if not start <= now < end:
        return {'error': '额度周期已变更，请刷新'}
    used = weekly['amount']['usedFraction']
    percent = f'{used * 100:.1f}'.removesuffix('.0') + '%'
    pace, tone = relative_pace(used, end - report['fetchedAt'], duration)
    try:
        directory = os.environ.get('TERN_PLUGIN_DATA')
        cache = Path(directory) / 'counts.sqlite' if directory else ':memory:'
        tokens = local_usage(SESSIONS, cache, start, now, meta['credentialId'])
    except (OSError, sqlite3.Error):
        tokens = None
    return dict(account=meta.get('email') or 'Cursor', used=min(used, 1), percent=percent,
                reset=datetime.fromtimestamp(end / 1000).strftime('%m/%d %H:%M'),
                summary=f'{percent}  {countdown(end - now)}', pace=pace, paceTone=tone,
                updated=datetime.fromtimestamp(report['fetchedAt'] / 1000).strftime('%H:%M 更新'),
                tone='error' if used >= .95 else 'warn' if used >= .8 else 'muted', tokens=tokens)


def main():
    try:
        return snapshot(usage(), time.time_ns() // 1000000)
    except FileNotFoundError:
        return {'error': '未找到 OMP'}
    except subprocess.TimeoutExpired:
        return {'error': 'OMP 读取超时，请刷新'}
    except (OSError, subprocess.CalledProcessError, ValueError, TypeError, KeyError):
        return {'error': '读取失败，请检查 omp usage --provider cursor'}


if __name__ == '__main__':
    print(json.dumps(main(), ensure_ascii=False))
