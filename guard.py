"""Standalone Meter packages each ship this guard. Tern children survive VM reloads."""
import json
import os
from pathlib import Path
import sys
import time

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


def cached(lock):
    lock.seek(0)
    raw = lock.read()
    if not raw:
        return None
    try:
        entry = json.loads(raw)
        now = time.time()
        data = entry['data']
        if isinstance(data, dict) and 0 <= now - entry['saved'] < 15:
            if data.get('resetAt') is None or data['resetAt'] > now * 1000:
                return data
    except (ValueError, KeyError, TypeError):
        # An interrupted writer can leave a partial snapshot, not a stale OS lock.
        return None


def save_display(path, result):
    # Only the lock owner writes. Never publish a partial file to a reloading window.
    if result.get('error') and not result.get('signedOut'):
        return
    if result.get('signedOut') or (result.get('resetAt') or 0) <= time.time() * 1000:
        path.unlink(missing_ok=True)
        return
    preview = {key: result[key] for key in ('percent', 'used', 'tone', 'resetAt')}
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(preview), encoding='utf-8')
    tmp.replace(path)


def guarded(query, *, manual=False, redeem=False):
    directory = os.environ.get('TERN_PLUGIN_DATA')
    if not directory:
        return query()
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        os.chdir(root)  # Release the install directory before running external tools.
    # Keep the same inode. Only the lock owner reads or replaces its contents.
    with (root / 'refresh.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            if redeem:
                return {'error': '正在更新，未执行重置，请刷新后重新确认'}
            return {'pending': True}

        if not manual and not redeem:
            data = cached(lock)
            if data is not None:
                return data
        display = root / 'display.json'
        lock.truncate(0)
        if redeem:
            display.unlink(missing_ok=True)
        result = query()
        try:
            save_display(display, result)
        except OSError:
            pass  # A failed preview write must not discard a live result.
        if not redeem:
            data = result.copy()
            if 'account' in data:
                data['account'] = '短期缓存'
            if data.pop('target', None):
                data['reason'] = '请先刷新核对重置次数'
            lock.write(json.dumps(dict(saved=time.time(), data=data)).encode())
        return result


def run(query, redeem=None):
    args = sys.argv[1:]
    if args in ([], ['refresh']):
        data = guarded(query, manual=bool(args))
    elif redeem and len(args) == 2 and args[0] == 'redeem':
        data = guarded(lambda: redeem(args[1]), redeem=True)
    else:
        sys.exit(2)
    print(json.dumps(data, ensure_ascii=False))
