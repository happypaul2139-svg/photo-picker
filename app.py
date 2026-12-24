import sys, os, threading, sqlite3, json, time, hashlib, shutil, subprocess, re, shlex
import base64, datetime, io, tempfile, webbrowser, secrets
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
from PIL import Image, ImageOps
H = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
sys.path.insert(0, str(H / 'pan'))
import save, oauth
from iphone import reader
from photos import GPS_VER, MetaCache, assign_bursts, compute_visual, fix_gps_drift, guess_category, inspect_header_bytes, inspect_image, inspect_meta_dict
from places import nearest as nearest_place
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pillow_heif = None
os.umask(0o077)
P = Path.home() / '.shiguang-album'
HOST = '127.0.0.1:18746'
EXT = {'.heic', '.heif', '.jpg', '.jpeg', '.png', '.webp', '.gif', '.mpo', '.bmp', '.tiff', '.tif'}
guard = threading.RLock()
album = None
job = {'message': '', 'busy': False, 'progress': None}
stop = threading.Event()
_meta = None
_meta_lock = threading.Lock()


def meta_cache():
    global _meta
    target = P / 'meta.sqlite'
    with _meta_lock:
        if _meta is None or _meta.path != target:
            _meta = MetaCache(target)
        return _meta


def key(x):
    return hashlib.sha256(str(x).encode()).hexdigest()


def _real_adb(*args):
    try:
        return subprocess.check_output(['adb', *args], stderr=subprocess.DEVNULL, timeout=120)
    except Exception:
        raise save.Stop('请检查 ADB、USB 调试和手机授权，保持一台安卓手机连接。') from None


adb = _real_adb


def _apply_meta(row, info):
    for field in ('cat', 'place', 'camera', 'w', 'h', 'dhash', 'sharp', 'chist', 'lat', 'lon'):
        if field in info:
            row[field] = info[field]
    if row.get('lat') is not None and row.get('lon') is not None:
        try:
            row['place'] = nearest_place(row['lat'], row['lon'])
        except Exception:
            pass
    if info.get('exif_ts') is not None and not row.get('exif_applied'):
        try:
            dt = datetime.datetime.fromtimestamp(info['exif_ts'])
            row['day'] = dt.strftime('%Y-%m-%d')
            row['clock'] = dt.strftime('%H:%M:%S')
            row['ts'] = info['exif_ts']
            row['exif_applied'] = True
        except (ValueError, OverflowError, OSError):
            pass
    if info.get('gps_ver') == GPS_VER:
        row['meta_ready'] = True
    if info.get('dhash'):
        row['inspected'] = True


def _has_place(place):
    return bool(place) and place not in ('无定位', '待读取位置')


def _scan_reporter(total, label):
    started = time.monotonic()
    last_emit = 0.0
    lock = threading.Lock()
    state = dict(done=0, cached=0, fresh=0, located=0)

    def emit(current_name='', force=False):
        nonlocal last_emit
        with lock:
            now = time.monotonic()
            if not force and now - last_emit < 0.08:
                return
            last_emit = now
            elapsed = max(0.001, now - started)
            fresh = state['fresh']
            speed = fresh / elapsed if fresh > 0 else 0.0
            rem = max(0, total - state['done'])
            eta = round(rem / speed) if speed >= 0.5 and rem > 0 else (0 if rem == 0 else None)
            job['progress'] = dict(
                phase='scan',
                label=label,
                done=state['done'],
                total=total,
                cached=state['cached'],
                fresh=fresh,
                located=state['located'],
                speed=round(speed, 1),
                eta=eta,
                current=current_name,
            )
            job['message'] = f"{label} · {state['done']} / {total}"

    return state, lock, emit


def _fetch_android_batch(serial, chunk):
    """Fetch 32KB headers for a batch of Android photos in one adb exec-out stream."""
    results = []
    if stop.is_set():
        return results
    quoted = ' '.join(shlex.quote(r['src']) for _, r in chunk)
    cmd = f'for p in {quoted}; do head -c 32768 "$p" 2>/dev/null | base64; echo "===SG_END==="; done'
    proc = subprocess.Popen(
        ['adb', '-s', serial, 'exec-out', cmd],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        for k, r in chunk:
            if stop.is_set():
                break
            lines = []
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                text = line.strip()
                if text == b'===SG_END===':
                    break
                if text:
                    lines.append(text)
            head = None
            if lines:
                try:
                    head = base64.b64decode(b''.join(lines))
                except Exception:
                    head = None
            info = None
            if head:
                try:
                    info = inspect_header_bytes(str(r['src']), r['name'], head)
                except Exception:
                    info = None
            results.append((k, info))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    return results


def _iter_android_headers(serial, items):
    """Fallback header iterator used when adb is mocked in tests."""
    for k, r in items:
        if stop.is_set():
            break
        try:
            data = adb('-s', serial, 'exec-out', 'cat ' + shlex.quote(r['src']))
            yield k, data[:32768] if data else None
        except Exception:
            yield k, None


def _parse_exif_dt(ex):
    sub = ex.get_ifd(34665) or {}
    t = sub.get(36867) or ex.get(306)
    if not t:
        return None
    try:
        dt = datetime.datetime.strptime(str(t).strip()[:19], '%Y:%m:%d %H:%M:%S')
        subsec = str(sub.get(37521) or '').strip()
        if subsec.isdigit():
            dt = dt.replace(microsecond=int(subsec[:6].ljust(6, '0')))
        return dt
    except ValueError:
        return None


def scan(cfg, collect_meta=True):
    rows = {}
    skipped = 0
    cache = meta_cache()
    cached_all = cache.get_all()

    def add(src, size, dt, version, info=None):
        name = Path(src).name
        if not size or Path(name).suffix.lower() not in EXT:
            return None
        if cfg['year'] and str(dt.year) != cfg['year']:
            return None
        k = key((cfg.get('device'), str(src), size, version))
        row = dict(
            id=k, src=src, name=name, size=size,
            day=dt.strftime('%Y-%m-%d'), clock=dt.strftime('%H:%M:%S'),
            ts=dt.timestamp(), version=version,
            cat=guess_category(str(src), name),
            place='', camera='', inspected=False, meta_ready=False,
        )
        if info:
            _apply_meta(row, info)
        rows[k] = row
        return row

    if cfg['input'] == 'iphone':
        if not pillow_heif:
            raise save.Stop('请使用新版启动器加载 HEIC 解码组件后再试。')
        job['message'] = '正在连接 iPhone，请解锁并信任电脑。首次读取照片目录可能需要几分钟。'
        session, data = reader.start(P, stop)
        cfg['device'] = key(data['device'])
        cfg['iosSession'] = session
        for item in data['items']:
            name = Path(item['name']).name
            if Path(name).suffix.lower() not in EXT:
                continue
            try:
                stamp = float(item['date'])
                size = int(item['size'])
                if size <= 0 or stamp <= 0:
                    raise ValueError
                src = key(item['folder']) + '/' + name
                identity = key((cfg['device'], src, size, stamp))
                if identity in rows:
                    raise ValueError
                cached = cached_all.get(identity)
                row = add(src, size, datetime.datetime.fromtimestamp(stamp), stamp, cached)
                if row is not None:
                    row['handle'] = int(item['index'])
                    row['_raw_folder'] = str(item['folder'])
                    if not cached:
                        row['cat'] = guess_category(str(item['folder']) + '/' + name, name)
            except (ValueError, OverflowError, OSError):
                skipped += 1
        if not rows:
            reader.close()
            raise save.Stop('未找到符合条件的 iPhone 照片，请检查年份、信任授权和本机原片。')
        if collect_meta:
            st_prog, _, emit = _scan_reporter(len(rows), '正在扫描 iPhone 照片元信息（时间 / 位置 / 类目）')
            emit('', force=True)
            pending_db = []
            try:
                for k, r in rows.items():
                    if stop.is_set():
                        raise save.Stop('已停止扫描，已识别的元信息已缓存，下次可继续。')
                    if r.get('meta_ready'):
                        st_prog['cached'] += 1
                    else:
                        raw_meta = reader.metadata(cfg['iosSession'], r['handle'], stop)
                        info = inspect_meta_dict(r.get('_raw_folder', '') + '/' + r['name'], r['name'], raw_meta)
                        _apply_meta(r, info)
                        pending_db.append((k, info))
                        if len(pending_db) >= 50:
                            cache.put_many(pending_db)
                            pending_db.clear()
                        st_prog['fresh'] += 1
                    if _has_place(r.get('place')):
                        st_prog['located'] += 1
                    st_prog['done'] += 1
                    emit(r['name'])
            finally:
                cache.put_many(pending_db)
            emit('', force=True)
        for r in rows.values():
            r.pop('_raw_folder', None)
    elif cfg['input'] == 'usb':
        serial = adb('-d', 'get-serialno').decode().strip()
        if not serial or serial == 'unknown':
            raise save.Stop('请在手机上允许 USB 调试。')
        cfg['device'] = serial
        job['message'] = '正在读取安卓手机照片列表…'
        data = adb('-s', serial, 'exec-out', 'content query --uri content://media/external/images/media --projection _size:datetaken:date_modified:_data')
        for line in data.decode(errors='replace').splitlines():
            match = re.fullmatch(r'Row: \d+ _size=(\d+), datetaken=(\d+|NULL|null), date_modified=(\d+), _data=(.+)', line)
            if not match:
                continue
            size, t, mod, path = match.groups()
            if not path.startswith('/storage/') or '..' in Path(path).parts:
                continue
            try:
                size_i = int(size)
                dt = datetime.datetime.fromtimestamp(int(t) / 1000 if t.isdigit() and int(t) else int(mod))
                identity = key((cfg['device'], path, size_i, mod))
                add(path, size_i, dt, mod, cached_all.get(identity))
            except (ValueError, OSError):
                skipped += 1
        if rows and collect_meta:
            st_prog, st_lock, emit = _scan_reporter(len(rows), '正在并发扫描安卓照片元信息（时间 / 位置 / 类目）')
            emit('', force=True)
            todo = []
            for k, r in rows.items():
                if r.get('meta_ready'):
                    st_prog['cached'] += 1
                    if _has_place(r.get('place')):
                        st_prog['located'] += 1
                    st_prog['done'] += 1
                else:
                    todo.append((k, r))
            emit('', force=True)
            if todo:
                if adb is _real_adb:
                    batch_size = 40
                    batches = [todo[i:i + batch_size] for i in range(0, len(todo), batch_size)]
                    with ThreadPoolExecutor(max_workers=6) as pool:
                        futures = [pool.submit(_fetch_android_batch, serial, chunk) for chunk in batches]
                        for fut in as_completed(futures):
                            if stop.is_set():
                                for f in futures:
                                    f.cancel()
                                raise save.Stop('已停止扫描，已识别的元信息已缓存，下次可继续。')
                            batch_res = fut.result()
                            to_save = []
                            last_name = ''
                            loc_delta = 0
                            for k, info in batch_res:
                                r = rows[k]
                                last_name = r['name']
                                if info:
                                    _apply_meta(r, info)
                                    to_save.append((k, info))
                                if _has_place(r.get('place')):
                                    loc_delta += 1
                            cache.put_many(to_save)
                            with st_lock:
                                st_prog['fresh'] += len(batch_res)
                                st_prog['done'] += len(batch_res)
                                st_prog['located'] += loc_delta
                            emit(last_name)
                else:
                    pending_db = []
                    try:
                        for k, head in _iter_android_headers(serial, todo):
                            if stop.is_set():
                                raise save.Stop('已停止扫描，已识别的元信息已缓存，下次可继续。')
                            r = rows[k]
                            if head:
                                try:
                                    info = inspect_header_bytes(str(r['src']), r['name'], head)
                                    _apply_meta(r, info)
                                    pending_db.append((k, info))
                                except Exception:
                                    pass
                            if _has_place(r.get('place')):
                                st_prog['located'] += 1
                            st_prog['fresh'] += 1
                            st_prog['done'] += 1
                            emit(r['name'])
                    finally:
                        cache.put_many(pending_db)
            emit('', force=True)
    else:
        root = Path(cfg['source'])
        job['message'] = '正在枚举目录中的图片文件…'
        files = []
        for f in root.rglob('*'):
            if stop.is_set():
                raise save.Stop('已停止扫描')
            if f.suffix.lower() not in EXT or f.is_symlink() or not f.is_file() or any(a.startswith('.') for a in f.relative_to(root).parts):
                continue
            files.append(f)
        st_prog, st_lock, emit = _scan_reporter(len(files), '正在并发扫描照片元信息（时间 / 位置 / 类目）')
        emit('', force=True)
        uncached = []
        for f in files:
            if stop.is_set():
                raise save.Stop('已停止扫描，已扫描的元信息已缓存，下次可继续。')
            try:
                st = f.stat()
                k = key((cfg.get('device'), str(f), st.st_size, st.st_mtime_ns))
                cached = cached_all.get(k)
                if cached and cached.get('gps_ver') == GPS_VER and 'exif_ts' in cached:
                    exif_ts = cached['exif_ts']
                    dt = datetime.datetime.fromtimestamp(exif_ts) if exif_ts is not None else datetime.datetime.fromtimestamp(st.st_mtime)
                    row = add(f, st.st_size, dt, st.st_mtime_ns, cached)
                    st_prog['cached'] += 1
                    if row and _has_place(row.get('place')):
                        st_prog['located'] += 1
                    st_prog['done'] += 1
                else:
                    uncached.append((f, st, k))
            except Exception:
                skipped += 1
                st_prog['done'] += 1
        emit('', force=True)
        if uncached:
            def _inspect_local(item):
                f, st, k = item
                if stop.is_set():
                    return None
                with Image.open(f) as im:
                    ex = im.getexif()
                    exif_dt = _parse_exif_dt(ex)
                    dt = exif_dt or datetime.datetime.fromtimestamp(st.st_mtime)
                    info = inspect_image(str(f), f.name, im, ex, in_place=True)
                info['exif_ts'] = exif_dt.timestamp() if exif_dt else None
                return f, st, k, dt, info

            pending_db = []
            workers = min(6, os.cpu_count() or 4)
            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_inspect_local, item) for item in uncached]
                    for fut in as_completed(futures):
                        if stop.is_set():
                            for f in futures:
                                f.cancel()
                            raise save.Stop('已停止扫描，已扫描的元信息已缓存，下次可继续。')
                        try:
                            res = fut.result()
                            if res is None:
                                continue
                            f, st, k, dt, info = res
                            pending_db.append((k, info))
                            if len(pending_db) >= 50:
                                cache.put_many(pending_db)
                                pending_db.clear()
                            row = add(f, st.st_size, dt, st.st_mtime_ns, info)
                            with st_lock:
                                st_prog['fresh'] += 1
                                st_prog['done'] += 1
                                if row and _has_place(row.get('place')):
                                    st_prog['located'] += 1
                            emit(f.name)
                        except Exception:
                            skipped += 1
                            with st_lock:
                                st_prog['done'] += 1
            finally:
                cache.put_many(pending_db)
        emit('', force=True)
    if not rows:
        raise save.Stop('未找到支持的图片，请检查来源、年份和访问权限。')
    names = set()
    for k, r in sorted(rows.items()):
        name = r['name']
        try:
            save.component(name)
        except save.Stop:
            name = k[:16] + Path(name).suffix
        if name.casefold() in names:
            name = Path(name).stem + '_' + k[:10] + Path(name).suffix
        r['name'] = name
        names.add(name.casefold())
    ordered = dict(sorted(rows.items(), key=lambda x: (x[1]['ts'], x[1]['name'])))
    fix_gps_drift(ordered)
    assign_bursts(ordered)
    return ordered, skipped


@contextmanager
def original(cfg, r):
    if cfg['input'] == 'iphone':
        with tempfile.TemporaryDirectory(dir=P) as tmp:
            f = reader.fetch(cfg['iosSession'], r['handle'], Path(tmp), r['size'])
            with Image.open(f) as check:
                check.verify()
            yield f
    elif cfg['input'] == 'usb':
        with tempfile.TemporaryDirectory(dir=P) as tmp:
            f = Path(tmp) / 'photo'
            data = adb('-s', cfg['device'], 'exec-out', 'cat ' + shlex.quote(r['src']))
            if len(data) != r['size']:
                raise save.Stop('手机照片发生变化，请重新扫描。')
            f.write_bytes(data)
            with Image.open(f) as check:
                check.verify()
            yield f
    else:
        f = r['src']
        if f.is_symlink() or f.stat().st_mtime_ns != r['version'] or f.stat().st_size != r['size']:
            raise save.Stop('源文件有变化，请重新扫描。')
        yield f


def copy_album(cfg, rows, folder):
    if not folder.strip():
        raise save.Stop('请选择手机原图保存目录。')
    root = Path(folder).expanduser().resolve()
    cache_root = P.expanduser().resolve()
    if root == cache_root or cache_root in root.parents:
        raise save.Stop('请勿使用程序缓存目录。')
    if cfg['output'] == 'local':
        target = Path(cfg['dest'])
        if root == target or root in target.parents or target in root.parents:
            raise save.Stop('原图与精选目录需要相互独立。')
    root.mkdir(parents=True, exist_ok=True)
    marker = P / ('copy-' + key(root) + '.sqlite')
    db = sqlite3.connect(marker)
    try:
        db.execute('create table if not exists copies(id text primary key, hash text, size integer, mtime_ns integer, name text)')
        cols = {row[1] for row in db.execute('pragma table_info(copies)')}
        for col, typ in (('size', 'integer'), ('mtime_ns', 'integer'), ('name', 'text')):
            if col not in cols:
                db.execute(f'alter table copies add column {col} {typ}')
        cache = meta_cache()
        known = {}
        known_names = {}
        for cid, chash, csize, cmtime, cname in db.execute('select id, hash, size, mtime_ns, name from copies'):
            known[cid] = (chash, csize, cmtime, cname)
            if cname:
                known_names[cname.casefold()] = cid

        total_count = len(rows)
        total_bytes = sum(r['size'] for r in rows.values())
        plan = []
        skip_count = 0
        skip_bytes = 0
        need_count = 0
        need_bytes = 0
        for k, r in rows.items():
            rec = known.get(k)
            name = (rec[3] if rec and rec[3] else None) or r['name']
            dest = root / name
            if dest.exists():
                if dest.is_symlink():
                    raise save.Stop('原图目录包含符号链接文件，已停止。请指定独立的本地目录。')
                st = dest.stat()
                if rec and rec[1] is not None and rec[2] is not None and st.st_size == r['size'] == rec[1] and st.st_mtime_ns == rec[2]:
                    r['name'] = name
                    plan.append((k, r, dest, 'skip', st))
                    skip_count += 1
                    skip_bytes += r['size']
                    continue
                if rec and st.st_size == r['size'] and hashlib.sha256(dest.read_bytes()).hexdigest() == rec[0]:
                    with db:
                        db.execute('update copies set size=?, mtime_ns=?, name=? where id=?', (st.st_size, st.st_mtime_ns, name, k))
                    r['name'] = name
                    plan.append((k, r, dest, 'skip', st))
                    skip_count += 1
                    skip_bytes += r['size']
                    continue
                owner = known_names.get(name.casefold())
                if owner and owner != k:
                    alt = Path(name).stem + '_' + k[:10] + Path(name).suffix
                    dest = root / alt
                    if dest.exists():
                        raise save.Stop('原图目录有同名文件，未覆盖。请指定独立的目录。')
                    r['name'] = alt
                    plan.append((k, r, dest, 'copy', None))
                    need_count += 1
                    need_bytes += r['size']
                    continue
                raise save.Stop('原图目录有同名文件，未覆盖。请指定独立的目录。')
            r['name'] = name
            plan.append((k, r, dest, 'copy', None))
            need_count += 1
            need_bytes += r['size']

        copied_count = 0
        copied_bytes = 0
        skipped_done = 0
        done_count = 0
        started = time.monotonic()
        last_emit = 0.0

        def report(current_name='', force=False):
            nonlocal last_emit
            now = time.monotonic()
            if not force and now - last_emit < 0.08:
                return
            last_emit = now
            elapsed = max(0.001, now - started)
            speed = copied_bytes / elapsed if copied_bytes > 0 else 0.0
            rem_bytes = max(0, need_bytes - copied_bytes)
            eta = round(rem_bytes / speed) if speed > 1024 and rem_bytes > 0 else (0 if rem_bytes == 0 else None)
            job['progress'] = dict(
                phase='copy',
                done=done_count,
                total=total_count,
                copied=copied_count,
                need=need_count,
                skipped=skipped_done,
                skip_total=skip_count,
                bytes=copied_bytes,
                need_bytes=need_bytes,
                done_bytes=skip_bytes + copied_bytes,
                total_bytes=total_bytes,
                speed=round(speed),
                eta=eta,
                current=current_name,
            )
            if need_count:
                prefix = f'增量复制原图（跳过 {skip_count} 张）' if skip_count else '复制原图'
                job['message'] = f'{prefix} · {copied_count} / {need_count}'
            else:
                job['message'] = f'已快速校验全部 {total_count} 张已有照片'

        report('', force=True)
        for k, r, dest, action, st in plan:
            if stop.is_set():
                raise save.Stop('已停止复制，重新扫描可断点续拷。')
            if action == 'skip':
                dest_key = key((None, str(dest), st.st_size, st.st_mtime_ns))
                info = cache.get(dest_key) or cache.get(k)
                if info is None:
                    with Image.open(dest) as im:
                        ex = im.getexif()
                        exif_dt = _parse_exif_dt(ex)
                        info = inspect_image(str(r['src']), r['name'], im, ex, in_place=True)
                    info['exif_ts'] = exif_dt.timestamp() if exif_dt else None
                    cache.put(k, info)
                    cache.put(dest_key, info)
                elif not cache.get(dest_key):
                    cache.put(dest_key, info)
                _apply_meta(r, info)
                r.update(src=dest, version=st.st_mtime_ns)
                skipped_done += 1
                done_count += 1
                report(r['name'])
                continue

            report(r['name'], force=(copied_count == 0))
            with original(cfg, r) as f:
                h = hashlib.sha256()
                written = 0
                try:
                    with dest.open('xb') as out, f.open('rb') as inp:
                        while True:
                            if stop.is_set():
                                raise save.Stop('已停止复制，重新扫描可断点续拷。')
                            buf = inp.read(1048576)
                            if not buf:
                                break
                            out.write(buf)
                            h.update(buf)
                            written += len(buf)
                            copied_bytes += len(buf)
                            report(r['name'])
                    st_new = dest.stat()
                    if written != r['size'] or st_new.st_size != r['size']:
                        raise IOError('size mismatch')
                except FileExistsError:
                    raise
                except Exception:
                    dest.unlink(missing_ok=True)
                    raise
                digest = h.hexdigest()
                with db:
                    db.execute('insert or replace into copies(id, hash, size, mtime_ns, name) values (?,?,?,?,?)',
                               (k, digest, st_new.st_size, st_new.st_mtime_ns, r['name']))
            with Image.open(dest) as im:
                ex = im.getexif()
                exif_dt = _parse_exif_dt(ex)
                info = inspect_image(str(r['src']), r['name'], im, ex, in_place=True)
            info['exif_ts'] = exif_dt.timestamp() if exif_dt else None
            _apply_meta(r, info)
            r.update(src=dest, version=st_new.st_mtime_ns)
            cache.put(k, info)
            cache.put(key((None, str(dest), st_new.st_size, st_new.st_mtime_ns)), info)
            copied_count += 1
            done_count += 1
            report(r['name'], force=True)
    finally:
        db.close()
    if cfg['input'] == 'iphone':
        reader.close()
    cfg.update(input='folder', source=str(root))
    fix_gps_drift(rows)
    assign_bursts(rows)
    return dict(copied=copied_count, skipped=skipped_done)


def preview(cfg, r):
    path = P / 'thumb' / r['id']
    path.parent.mkdir(parents=True, exist_ok=True)
    need_meta = not r.get('meta_ready')
    need_visual = not r.get('inspected')
    if not path.exists() or need_meta or need_visual:
        with original(cfg, r) as f, Image.open(f) as im:
            ex = im.getexif() if need_meta else None
            orig_size = im.size
            im.draft('RGB', (896, 896))
            im.thumbnail((896, 896))
            if need_meta:
                info = inspect_image(str(r['src']), r['name'], im, ex, orig_size=orig_size, in_place=False)
                meta_cache().put(r['id'], info)
                with guard:
                    _apply_meta(r, info)
                    if album and r['id'] in album.rows:
                        assign_bursts(album.rows)
                        album.meta_rev += 1
            elif need_visual:
                dhash, sharp, chist = compute_visual(im, in_place=False)
                merged = dict(meta_cache().get(r['id']) or {}, dhash=dhash, sharp=sharp, chist=chist, meta_ready=True, gps_ver=GPS_VER)
                meta_cache().put(r['id'], merged)
                with guard:
                    r['dhash'] = dhash
                    r['sharp'] = sharp
                    r['chist'] = chist
                    r['inspected'] = True
                    if album and r['id'] in album.rows:
                        assign_bursts(album.rows)
                        album.meta_rev += 1
            if not path.exists():
                x = ImageOps.exif_transpose(im).convert('RGB')
                x.info.clear()
                tmp = path.with_suffix('.' + secrets.token_hex(6))
                x.save(tmp, 'JPEG', quality=84)
                tmp.replace(path)
    return path.read_bytes()


class Target:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.root = cfg['dest'] if cfg['output'] == 'local' else '/apps/' + cfg['app'] + '/' + cfg['dest']

    def token(self):
        with self.lock:
            info = oauth.session('get')
            if info['app'] != self.cfg['app']:
                raise save.Stop('百度应用已改变，请重新配置。')
            return info['token']

    def send(self, r, gate):
        gate()
        with original(self.cfg, r) as f:
            gate()
            if self.cfg['output'] == 'pan':
                return save.upload(f, self.cfg['app'], r['name'], self.token(), self.cfg['dest'], gate=gate)
            dest = Path(self.root) / r['name']
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as out:
                tmp = Path(out.name)
            try:
                h = hashlib.sha256()
                with f.open('rb') as src, tmp.open('wb') as out:
                    for block in iter(lambda: src.read(1048576), b''):
                        gate()
                        out.write(block)
                        h.update(block)
                if tmp.stat().st_size != r['size']:
                    raise save.Stop('文件发生变化')
                gate('commit')
                try:
                    os.link(tmp, dest)
                except FileExistsError:
                    raise save.Stop('同名文件已存在，未覆盖。')
                except OSError:
                    with dest.open('xb') as out, tmp.open('rb') as src:
                        shutil.copyfileobj(src, out)
                return dict(path=str(dest), bytes=r['size'], fs_id=h.hexdigest())
            finally:
                tmp.unlink(missing_ok=True)

    def unpick(self, r, receipt):
        if self.cfg['output'] == 'local':
            p = Path(self.root) / r['name']
            if self.cfg['input'] == 'folder' and not r['src'].is_file():
                raise save.Stop('原图已不在来源目录，请先检查备份。')
            if p.is_symlink() or str(p) != receipt['path'] or hashlib.sha256(p.read_bytes()).hexdigest() != receipt['fs_id']:
                raise save.Stop('副本已变化，未删除。')
            p.unlink()
            return
        t = self.token()
        path = self.root + '/' + r['name']
        item = save.request('https://pan.baidu.com/rest/2.0/xpan/multimedia', dict(method='filemetas', access_token=t, fsids=json.dumps([int(receipt['fs_id'])])))['list'][0]
        if item['path'] != path or receipt['path'] != path or str(item['fs_id']) != str(receipt['fs_id']) or item['size'] != r['size'] or int(item['isdir']):
            raise save.Stop('副本已变化，未删除。')
        result = save.request(save.CONTROL, dict(method='filemanager', access_token=t, opera='delete'), form={'async': 0, 'filelist': json.dumps([path])})
        if result.get('taskid') or not result.get('info') or any(i.get('errno') != 0 for i in result['info']):
            raise save.Stop('未确认删除，请核对网盘。')


class Cancelled(save.Stop):
    pass


class Album:
    def __init__(self, rows, path, cloud):
        self.rows = rows
        self.cloud = cloud
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(3)
        self.jobs = {}
        self.removing = set()
        self.grace = 3
        self.meta_rev = 1
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("create table if not exists picks(id text primary key, state text, detail text)")
        with self.db:
            self.db.execute("delete from picks where state='stopping'")
            self.db.execute("update picks set state='error', detail='服务中断，请核对后重选' where state in ('queued','sending','commit')")

    def state(self):
        with self.lock:
            return {k: ['removing' if k in self.removing else s, d if s == 'error' else hashlib.sha256(d.encode()).hexdigest() if s == 'done' else ''] for k, s, d in self.db.execute('select * from picks') if k in self.rows}

    def unpick(self, k, version):
        with self.lock:
            record = self.db.execute("select detail from picks where id=? and state='done'", (k,)).fetchone()
            if k in self.removing or not record or hashlib.sha256(record[0].encode()).hexdigest() != version:
                raise save.Stop('记录已变化，请刷新后核对。')
            self.removing.add(k)
        try:
            self.cloud.unpick(self.rows[k], json.loads(record[0]))
            with self.lock, self.db:
                self.db.execute("delete from picks where id=? and state='done' and detail=?", (k, record[0]))
        finally:
            with self.lock:
                self.removing.discard(k)

    def change(self, op, ids):
        if not isinstance(ids, list) or not ids or len(ids) > len(self.rows) or any(k not in self.rows for k in ids):
            raise ValueError
        jobs = []
        with self.lock, self.db:
            for k in dict.fromkeys(ids):
                if op == 'auto':
                    if self.db.execute("insert or ignore into picks values(?,'queued','')", (k,)).rowcount:
                        jobs.append(k)
                elif op in ('remove', 'cancel'):
                    if k in self.jobs:
                        event, _ = self.jobs[k]
                        if self.db.execute("delete from picks where id=? and state='queued'", (k,)).rowcount:
                            event.set()
                            del self.jobs[k]
                        elif self.db.execute("update picks set state='stopping' where id=? and state='sending'", (k,)).rowcount:
                            event.set()
                    if op == 'cancel':
                        continue
                    self.db.execute("delete from picks where id=? and state in ('pick','error')", (k,))
                else:
                    raise ValueError
            for k in jobs:
                self.jobs[k] = (threading.Event(), time.monotonic() + self.grace)
                self.pool.submit(self.work, k, *self.jobs[k])

    def work(self, k, event, deadline):
        if event.wait(max(0, deadline - time.monotonic())):
            return

        def gate(stage='check'):
            with self.lock, self.db:
                if event.is_set():
                    raise Cancelled()
                if stage in ('sending', 'commit'):
                    self.db.execute('update picks set state=? where id=?', (stage, k))

        state, detail = 'error', '未收到有效回执，请检查网络和授权后重试'
        try:
            gate('sending')
            r = self.rows[k]
            receipt = self.cloud.send(r, gate)
            if Path(receipt['path']) != Path(self.cloud.root) / r['name'] or receipt['bytes'] != r['size'] or not receipt['fs_id']:
                raise ValueError
            state, detail = 'done', json.dumps(receipt)
        except save.Stop as e:
            detail = str(e)
        except (Exception, SystemExit):
            pass
        with self.lock, self.db:
            if self.jobs.get(k, (None,))[0] is not event:
                return
            del self.jobs[k]
            if event.is_set() and state != 'done':
                self.db.execute('delete from picks where id=?', (k,))
            else:
                self.db.execute('update picks set state=?,detail=? where id=?', (state, detail, k))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def ok(self):
        return self.headers.get('Host') == HOST and self.headers.get('Sec-Fetch-Site') not in ('cross-site', 'same-site')

    def reply(self, data, kind='application/json', extra_headers=None):
        if kind == 'application/json':
            data = json.dumps(data, separators=(',', ':')).encode()
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private,max-age=3600' if self.path.startswith('/t/') else 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, str(hv))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def do_GET(self):
        if not self.ok() and not (self.path == '/' and self.headers.get('Host') == HOST):
            return self.send_error(403)
        if self.path == '/':
            return self.reply((H / 'index.html').read_bytes(), 'text/html;charset=utf-8')
        a = album
        if self.path == '/job':
            return self.reply(dict(
                job,
                config={k: v for k, v in a.cloud.cfg.items() if k not in ('device', 'iosSession')} if a else {},
                active=bool(a),
                dest=a.cloud.root if a else '',
                session=a.session if a else '',
            ))
        if self.path == '/pan':
            return self.reply(pan_status())
        if not a:
            return self.send_error(409)
        if self.path == '/state':
            return self.reply(a.state(), extra_headers={'X-Meta-Rev': a.meta_rev})
        if self.path == '/catalog':
            with guard:
                items = [{x: y for x, y in r.items() if x not in ('src', 'version', 'handle', 'dhash', 'chist', 'inspected', 'meta_ready', 'exif_applied', 'lat', 'lon', 'gps_ver')} for r in a.rows.values()]
                rev = a.meta_rev
            return self.reply(items, extra_headers={'X-Meta-Rev': rev})
        r = a.rows.get(self.path[3:])
        if r:
            try:
                if self.path.startswith('/t/'):
                    return self.reply(preview(a.cloud.cfg, r), 'image/jpeg')
                if self.path.startswith('/o/'):
                    import mimetypes
                    with original(a.cloud.cfg, r) as f:
                        if Path(r['name']).suffix.lower() in ('.heic', '.heif', '.tif', '.tiff'):
                            with Image.open(f) as im:
                                out = io.BytesIO()
                                ImageOps.exif_transpose(im).convert('RGB').save(out, 'JPEG', quality=95)
                                return self.reply(out.getvalue(), 'image/jpeg')
                        return self.reply(f.read_bytes(), mimetypes.guess_type(r['name'])[0] or 'image/jpeg')
            except Exception:
                return self.send_error(404)
        self.send_error(404)

    def do_POST(self):
        if not self.ok() or self.headers.get('Origin') != 'http://' + HOST or self.headers.get('Content-Type') != 'application/json':
            return self.send_error(403)
        try:
            n = int(self.headers['Content-Length'])
            if not 0 < n < 600000:
                raise ValueError
            obj = json.loads(self.rfile.read(n))
            if self.path == '/folder':
                home = Path.home()
                directory = Path(obj.get('path') or home).expanduser()
                if not directory.is_absolute():
                    raise save.Stop('请输入完整目录路径。')
                try:
                    directory = directory.resolve(strict=True)
                    if not directory.is_dir():
                        raise NotADirectoryError
                    entries = []
                    for child in directory.iterdir():
                        try:
                            if not child.name.startswith('.') and child.is_dir():
                                entries.append(child.name)
                        except OSError:
                            continue
                except OSError:
                    raise save.Stop('无法访问目录，请检查路径和文件夹读取权限。')
                shortcuts = [('个人目录', home), ('下载', home / 'Downloads'), ('桌面', home / 'Desktop'), ('图片', home / 'Pictures'), ('文稿', home / 'Documents'), ('外接磁盘', Path('/Volumes'))]
                if os.name == 'nt':
                    shortcuts.extend((x + ':', Path(x + ':/')) for x in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')
                return self.reply(dict(
                    path=str(directory), parent=str(directory.parent),
                    folders=sorted(entries, key=str.casefold),
                    shortcuts=[(title, str(path)) for title, path in shortcuts if path.is_dir()],
                    sep=os.sep,
                ))
            with guard:
                if self.path == '/pan':
                    action = obj.get('action')
                    if action == 'logout':
                        if job['busy'] or (album and album.jobs):
                            raise save.Stop('请等当前任务或同步完成后再断开网盘。')
                        oauth.session('logout')
                    elif action != 'status':
                        raise ValueError
                    return self.reply(pan_status())
                if self.path == '/stop':
                    stop.set()
                elif self.path == '/setup':
                    launch(obj)
                elif self.path == '/edit':
                    if not album or obj.get('session') != album.session:
                        raise save.Stop('相册已切换，请刷新。')
                    if obj['op'] == 'unpick':
                        if len(obj['ids']) != 1:
                            raise ValueError
                        album.unpick(obj['ids'][0], obj['version'])
                    elif obj['op'] in ('auto', 'remove', 'cancel'):
                        album.change(obj['op'], obj['ids'])
                    else:
                        raise ValueError
                    return self.reply(album.state())
                else:
                    return self.send_error(404)
            self.reply(dict(ok=True))
        except save.Stop as e:
            self.reply(dict(problem=str(e)))
        except Exception:
            self.reply(dict(problem='操作未完成，请检查目录、设备与授权。'))


def pan_status():
    try:
        info = oauth.session('status')
        valid = bool(info.get('renewable') or info.get('expires', 0) > time.time())
        return dict(
            connected=valid,
            expired=not valid,
            app=info.get('app', ''),
            renewable=bool(info.get('renewable')),
        )
    except save.Stop:
        return dict(connected=False, expired=False, app='', renewable=False)
    except Exception:
        return dict(connected=False, expired=False, app='', renewable=False)


def callback_info(uri):
    import socket
    pref = P / 'callback.txt'
    uri = uri.strip() or (pref.read_text().strip() if pref.exists() else oauth.uri)
    port = oauth.callback_port(uri)

    def available(n):
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', n))
            except OSError:
                return False
            return True

    ok = available(port)
    alt = next((n for n in range(18748, 18780) if available(n)), None) if not ok else None
    return dict(uri=uri, free=ok, suggestion=f'http://127.0.0.1:{alt}/oauth/callback' if alt else '')


def launch(o):
    if job['busy'] or album and album.jobs:
        raise save.Stop('请等待当前任务完成或先取消。')
    op = o['action']
    if op not in ('scan', 'login'):
        raise ValueError
    if op == 'login':
        info = callback_info('')
        o['uri'] = info['suggestion'] or info['uri']
    stop.clear()
    job.update(busy=True, message='正在准备…', error=False, progress=None)
    threading.Thread(target=run, args=(op, o), daemon=True).start()


def run(op, o):
    global album
    try:
        if op == 'login':
            job['message'] = '请在本机窗口填写百度应用信息，在浏览器中授权'
            login_cmd = [sys.executable, '--pan-login'] if getattr(sys, 'frozen', False) else [sys.executable, str(H / 'pan/save.py'), 'login']
            result = subprocess.run(login_cmd, capture_output=True, env=dict(os.environ, SHIGUANG_CALLBACK=o['uri'], SHIGUANG_CONFIG=str(P), PYTHONIOENCODING='utf-8'))
            if result.returncode:
                reason = result.stderr.decode('utf8', 'replace').strip().splitlines()
                message = reason[-1] if reason else ''
                if message.startswith(('回调端口', '已取消', '未授权', '无法启动本机', '百度换取', '授权范围', '系统凭据库', '凭据正在', '没有取得', '百度没有', '没有填写', '操作未确认')):
                    raise save.Stop(message)
                raise save.Stop('百度授权未完成，请检查本机弹窗和系统凭据库。')
            job['message'] = '已连接百度网盘，请继续扫描。'
        elif op == 'scan':
            cfg = {k: o[k].strip() for k in ('input', 'source', 'output', 'dest', 'year')}
            if cfg['input'] == 'copy':
                cfg['input'] = 'usb'
            if cfg['input'] == 'icopy':
                cfg['input'] = 'iphone'
            if cfg['input'] not in ('usb', 'folder', 'iphone') or cfg['output'] not in ('pan', 'local'):
                raise ValueError
            if cfg['input'] == 'folder':
                if not cfg['source']:
                    raise save.Stop('请选择照片目录。')
                root = Path(cfg['source']).expanduser().resolve()
                if not root.is_dir():
                    raise save.Stop('照片目录不存在。')
                cfg['source'] = str(root)
            if not cfg['dest']:
                raise save.Stop('请填写保存目录。')
            if cfg['output'] == 'pan':
                save.parts(cfg['dest'])
                cfg['app'] = oauth.session('get')['app']
            else:
                target = Path(cfg['dest']).expanduser().resolve()
                cache_root = P.expanduser().resolve()
                if cfg['input'] == 'folder' and (target == root or root in target.parents or target in root.parents):
                    raise save.Stop('来源和保存目录需要相互独立。')
                if target == cache_root or cache_root in target.parents:
                    raise save.Stop('请选择缓存目录以外的位置。')
                target.mkdir(parents=True, exist_ok=True)
                cfg['dest'] = str(target)
            job['message'] = '正在读取并分析相册…'
            rows, skipped = scan(cfg, collect_meta=o['input'] not in ('copy', 'icopy'))
            if stop.is_set():
                raise save.Stop('已停止扫描')
            copy_stats = None
            if o['input'] in ('copy', 'icopy'):
                copy_stats = copy_album(cfg, rows, o['archive'])
            dest = Target(cfg)
            burst_count = len({r['burst'] for r in rows.values() if r.get('burst')})
            with guard:
                if cfg['input'] != 'iphone':
                    reader.close()
                if album:
                    if album.jobs:
                        raise save.Stop('正在同步，请稍后重新扫描。')
                    album.pool.shutdown()
                    album.db.close()
                album = Album(rows, P / (key((cfg['output'], dest.root)) + '.sqlite'), dest)
                album.session = secrets.token_hex(12)
            summary = f'已加载 {len(rows)} 张'
            if copy_stats:
                if copy_stats['skipped'] and copy_stats['copied']:
                    summary += f"（新增 {copy_stats['copied']} 张，跳过已有 {copy_stats['skipped']} 张）"
                elif copy_stats['skipped']:
                    summary += f"（全部 {copy_stats['skipped']} 张已存在，秒级跳过）"
                else:
                    summary += f"（已复制 {copy_stats['copied']} 张）"
            if burst_count:
                summary += f' · 识别 {burst_count} 组连拍'
            if skipped:
                summary += f' · 跳过无效 {skipped} 张'
            job['message'] = summary
    except save.Stop as e:
        job.update(message=str(e), error=True)
    except Exception:
        job.update(message='处理失败，请检查源文件、路径或设备连接。', error=True)
    finally:
        job['busy'] = False
        job['progress'] = None


if __name__ == '__main__':
    if '--pan-login' in sys.argv:
        try:
            oauth.session('login', None, save.component)
        except save.Stop as e:
            sys.exit(str(e))
        except Exception as e:
            sys.exit('操作未确认完成（' + type(e).__name__ + '）。')
        sys.exit(0)
    (P / 'thumb').mkdir(parents=True, exist_ok=True)
    try:
        httpd = ThreadingHTTPServer(('127.0.0.1', 18746), Handler)
    except OSError:
        if '--quiet' not in sys.argv:
            webbrowser.open('http://' + HOST + '/')
        sys.exit(0)
    if '--quiet' not in sys.argv:
        webbrowser.open('http://' + HOST + '/')
    httpd.serve_forever()
