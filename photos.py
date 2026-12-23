"""Local metadata classification, perceptual hash, sharpness, and burst grouping."""
import atexit, datetime, io, json, math, re, sqlite3, struct, threading
from pathlib import Path
from PIL import Image, ImageFilter, ImageStat
from places import coordinates, distance_km, location, nearest

GPS_VER = 4

CAT_CAMERA = '相机实拍'
CAT_SCREENSHOT = '截图'
CAT_WEB = '网络图片'
CAT_OTHER = '其他图片'

SCREENSHOT_DIRS = {
    'screenshots', 'screenshot', 'screen_capture', 'screencap', 'screencaptures',
    '截屏', '截图', '屏幕快照',
}
WEB_DIRS = {
    'weixin', 'wechat', 'micromsg', 'qq', 'qq_images', 'tim', 'download', 'downloads',
    'weibo', 'sina', 'xiaohongshu', 'rednote', 'xhs', 'douyin', 'tiktok', 'zhihu',
    'bilibili', 'twitter', 'instagram', 'telegram', 'whatsapp', 'facebook', 'pinterest',
    'reddit', 'browser', 'quark', 'ucdownloads', 'baidu', 'tieba', 'saved_pictures',
    '微信', '下载', '小红书', '微博', '知乎', '浏览器', '保存的图片',
}
CAMERA_DIRS = {'camera', 'dcim', '100apple', '101apple', '102apple', '相机'}

SCREENSHOT_NAME_RE = re.compile(
    r'(?:^|[\W_])(?:screenshot|screen[\s_-]?shot|screencap|snipaste|snagit|cleanshot|截屏|截图|屏幕快照)',
    re.IGNORECASE,
)
WEB_NAME_RE = re.compile(
    r'^(?:mmexport|wx_camera|micromsg|qq_pic|qq图片|weibo|xhs_|rednote|douyin|zhihu|bili_|download|web_|[0-9a-f]{32}$|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$)',
    re.IGNORECASE,
)
CAMERA_NAME_RE = re.compile(
    r'^(?:IMG[_-]\d|DSC\d|DSCF\d|DSCN\d|PXL_\d|MVIMG_\d|P\d{7}|_MG_\d|L\d{7}|SAM_\d|VID_|DJI_\d|HUAWEI|HONOR|MI\d)',
    re.IGNORECASE,
)

# Common phone/desktop screen resolutions (unordered width/height pairs)
SCREEN_SIZES = {
    (750, 1334), (828, 1792), (1080, 1920), (1080, 2160), (1080, 2240), (1080, 2280),
    (1080, 2310), (1080, 2340), (1080, 2376), (1080, 2400), (1080, 2408), (1080, 2412),
    (1125, 2436), (1170, 2532), (1179, 2556), (1200, 2670), (1206, 2622), (1220, 2712),
    (1242, 2208), (1242, 2688), (1260, 2800), (1280, 720), (1284, 2778), (1290, 2796),
    (1320, 2868), (1440, 2560), (1440, 2960), (1440, 3040), (1440, 3088), (1440, 3120),
    (1440, 3168), (1440, 3200), (1668, 2388), (1920, 1080), (2048, 2732), (2560, 1440),
    (2560, 1600), (2880, 1800), (3024, 1964), (3456, 2234), (3840, 2160),
}

LAP_KERNEL = ImageFilter.Kernel((3, 3), (0, -1, 0, -1, 4, -1, 0, -1, 0), scale=1, offset=128)


def _parts_lower(path_str):
    parts = re.split(r'[\\/]+', str(path_str or ''))
    return [p.casefold() for p in parts if p]


def guess_category(src_str, name=''):
    """Fast heuristic using path and filename before opening image bytes."""
    name = name or Path(str(src_str)).name
    stem = Path(name).stem
    ext = Path(name).suffix.lower()
    dirs = set(_parts_lower(src_str)[:-1])
    if dirs & SCREENSHOT_DIRS or SCREENSHOT_NAME_RE.search(stem):
        return CAT_SCREENSHOT
    if dirs & WEB_DIRS or WEB_NAME_RE.search(stem) or ext in ('.webp', '.gif'):
        return CAT_WEB
    if dirs & CAMERA_DIRS or CAMERA_NAME_RE.search(stem) or ext in ('.heic', '.heif', '.mpo'):
        return CAT_CAMERA
    return CAT_OTHER


def _clean_text(v):
    if isinstance(v, bytes):
        v = v.decode('utf8', 'ignore')
    return str(v or '').replace('\x00', '').strip()


def _format_camera(make, model):
    make, model = _clean_text(make), _clean_text(model)
    if not make and not model:
        return ''
    if model and make and model.casefold().startswith(make.casefold()):
        return model[:40]
    return f'{make} {model}'.strip()[:40]


def classify_image(src_str, name, im, exif, orig_size=None):
    """Classify image into 相机实拍 / 截图 / 网络图片 / 其他图片 from raw metadata."""
    stem = Path(name).stem
    ext = Path(name).suffix.lower()
    dirs = set(_parts_lower(src_str)[:-1])

    make = _clean_text(exif.get(271))
    model = _clean_text(exif.get(272))
    software = _clean_text(exif.get(305))
    sub = exif.get_ifd(34665) or {}
    user_comment = _clean_text(sub.get(37510))
    has_shoot_params = any(sub.get(tag) is not None for tag in (33434, 33437, 34855, 37386, 37377, 37378, 42036))
    has_camera_hw = bool(make or model)

    info_text = ' '.join(
        _clean_text(im.info.get(k))
        for k in ('Comment', 'Software', 'Description', 'Source', 'XML:com.adobe.xmp', 'xmp')
        if im is not None and im.info.get(k)
    )
    meta_blob = f'{software} {user_comment} {info_text}'.casefold()

    # 1. Explicit screenshot markers (path, filename, EXIF/PNG metadata)
    if (dirs & SCREENSHOT_DIRS or SCREENSHOT_NAME_RE.search(stem) or
            'screenshot' in meta_blob or 'screencap' in meta_blob or '截屏' in meta_blob or '截图' in meta_blob):
        return CAT_SCREENSHOT, ''

    # 2. Genuine camera photo (EXIF hardware or optical exposure metadata)
    if has_shoot_params or (has_camera_hw and not (dirs & WEB_DIRS)):
        return CAT_CAMERA, _format_camera(make, model)

    # 3. Web / social / downloaded directories & naming patterns
    if dirs & WEB_DIRS or WEB_NAME_RE.search(stem):
        return CAT_WEB, ''

    # 4. Heuristic fallback when no camera EXIF is present
    w, h = orig_size or (im.size if im is not None else (0, 0))
    pair = (min(w, h), max(w, h)) if w and h else (0, 0)
    is_screen_res = pair in SCREEN_SIZES or (pair[1], pair[0]) in SCREEN_SIZES
    aspect = max(w, h) / max(1, min(w, h)) if w and h else 1.0
    if ext == '.png':
        if is_screen_res or aspect >= 2.15:
            return CAT_SCREENSHOT, ''
        return CAT_WEB, ''
    if ext in ('.webp', '.gif'):
        return CAT_WEB, ''
    if ext in ('.jpg', '.jpeg'):
        if is_screen_res and not sub.get(36867):
            return CAT_SCREENSHOT, ''
        return CAT_WEB, ''
    return CAT_OTHER, ''


def _pixels(im):
    return im.get_flattened_data() if hasattr(im, 'get_flattened_data') else im.getdata()


def compute_visual(im, in_place=False):
    """Compute 64-bit dHash (16-hex), compact 64-bin RGB color histogram (128-hex), and sharpness."""
    if in_place:
        work = im
        try:
            work.draft('RGB', (256, 256))
        except Exception:
            pass
    else:
        work = im.copy()
    work.thumbnail((256, 256), Image.Resampling.BILINEAR)
    rgb = work.convert('RGB')
    gray = rgb.convert('L')

    # 64-bit dHash on 9x8 grayscale
    tiny = gray.resize((9, 8), Image.Resampling.BILINEAR)
    px = list(_pixels(tiny))
    bits = 0
    for y in range(8):
        off = y * 9
        for x in range(8):
            bits = (bits << 1) | (1 if px[off + x] > px[off + x + 1] else 0)
    dhash = f'{bits:016x}'

    # Compact 4x4x4 (64-bin) quantized RGB color histogram (pan/zoom invariant)
    small = rgb.resize((32, 32), Image.Resampling.BILINEAR)
    bins = [0] * 64
    for r, g, b in _pixels(small):
        bins[((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)] += 1
    total = sum(bins) or 1
    chist = bytes(min(255, round(x * 255 / total)) for x in bins).hex()

    # Focus sharpness: mean of top 4 sharpest tiles in a 4x4 grid (robust to bokeh)
    edges = gray.filter(LAP_KERNEL)
    ew, eh = edges.size
    if ew >= 32 and eh >= 32:
        tw, th = ew // 4, eh // 4
        vars_ = []
        for gy in range(4):
            for gx in range(4):
                crop = edges.crop((gx * tw, gy * th, (gx + 1) * tw, (gy + 1) * th))
                vars_.append(ImageStat.Stat(crop).var[0])
        vars_.sort(reverse=True)
        sharp = round(sum(vars_[:4]) / 4.0, 2)
    else:
        sharp = round(ImageStat.Stat(edges).var[0], 2)
    return dhash, sharp, chist


def inspect_image(src_str, name, im, exif=None, orig_size=None, in_place=False):
    """Extract category, offline location, camera model, dimensions, dHash, color histogram, and sharpness."""
    ex = exif if exif is not None else im.getexif()
    w, h = orig_size or im.size
    cat, camera = classify_image(src_str, name, im, ex, (w, h))
    coords = coordinates(im, ex)
    place = nearest(*coords) if coords else '无定位'
    dhash, sharp, chist = compute_visual(im, in_place=in_place)
    return dict(
        cat=cat, place=place, camera=camera, w=w, h=h, dhash=dhash, sharp=sharp, chist=chist,
        lat=coords[0] if coords else None, lon=coords[1] if coords else None,
        meta_ready=True, gps_ver=GPS_VER,
    )


def _parse_jpeg_header(raw):
    """Extract EXIF, optional XMP, embedded EXIF thumbnail, and dimensions from JPEG markers."""
    ex = Image.Exif()
    xmp = None
    thumb = None
    w = h = 0
    if len(raw) < 4 or raw[:2] != b'\xff\xd8':
        return ex, xmp, thumb, (w, h)
    i = 2
    n = len(raw)
    while i + 4 <= n:
        if raw[i] != 0xff:
            break
        while i < n and raw[i] == 0xff:
            i += 1
        if i >= n:
            break
        marker = raw[i]
        i += 1
        if marker in (0xd8, 0x01) or 0xd0 <= marker <= 0xd7:
            continue
        if marker in (0xd9, 0xda) or i + 2 > n:
            break
        length = struct.unpack('>H', raw[i:i + 2])[0]
        if length < 2:
            break
        end = i + length
        seg = raw[i + 2:min(end, n)]
        if marker == 0xe1:
            if seg.startswith(b'Exif\x00\x00') and not ex:
                try:
                    ex.load(seg)
                except Exception:
                    pass
                pos = seg.find(b'\xff\xd8\xff', 14)
                if pos > 0:
                    tend = seg.find(b'\xff\xd9', pos)
                    if tend > pos:
                        thumb = seg[pos:tend + 2]
            elif seg.startswith(b'http://ns.adobe.com/xap/1.0/\x00') and xmp is None:
                xmp = seg[29:]
        elif marker in (0xc0, 0xc1, 0xc2, 0xc3) and len(seg) >= 5 and not (w and h):
            h, w = struct.unpack('>HH', seg[1:5])
        if end > n:
            break
        i = end
    if not (w and h) and ex:
        sub = ex.get_ifd(34665) or {}
        w = int(sub.get(40962) or 0)
        h = int(sub.get(40963) or 0)
    return ex, xmp, thumb, (w, h)


def _exif_timestamp(ex):
    sub = ex.get_ifd(34665) or {}
    t = sub.get(36867) or ex.get(306)
    if not t:
        return None
    try:
        dt = datetime.datetime.strptime(str(t).strip()[:19], '%Y:%m:%d %H:%M:%S')
        subsec = str(sub.get(37521) or '').strip()
        if subsec.isdigit():
            dt = dt.replace(microsecond=int(subsec[:6].ljust(6, '0')))
        return dt.timestamp()
    except ValueError:
        return None


def inspect_header_bytes(src_str, name, raw_bytes):
    """Extract category, location, camera, dimensions, EXIF time, and optional embedded-thumb dHash."""
    if raw_bytes[:2] == b'\xff\xd8':
        ex, xmp, thumb, (w, h) = _parse_jpeg_header(raw_bytes)
        cat, camera = classify_image(src_str, name, None, ex, (w, h))
        coords = coordinates(None, ex, xmp)
        place = nearest(*coords) if coords else '无定位'
        exif_ts = _exif_timestamp(ex)
        info = dict(
            cat=cat, place=place, camera=camera, w=w, h=h, exif_ts=exif_ts,
            lat=coords[0] if coords else None, lon=coords[1] if coords else None,
            meta_ready=True, gps_ver=GPS_VER,
        )
        if thumb:
            try:
                with Image.open(io.BytesIO(thumb)) as tim:
                    dhash, sharp, chist = compute_visual(tim, in_place=True)
                info['dhash'] = dhash
                info['sharp'] = sharp
                info['chist'] = chist
            except Exception:
                pass
        return info
    with Image.open(io.BytesIO(raw_bytes)) as im:
        ex = im.getexif()
        w, h = im.size
        cat, camera = classify_image(src_str, name, im, ex, (w, h))
        coords = coordinates(im, ex)
        place = nearest(*coords) if coords else '无定位'
        exif_ts = _exif_timestamp(ex)
    return dict(
        cat=cat, place=place, camera=camera, w=w, h=h, exif_ts=exif_ts,
        lat=coords[0] if coords else None, lon=coords[1] if coords else None,
        meta_ready=True, gps_ver=GPS_VER,
    )


def inspect_meta_dict(src_str, name, meta):
    """Extract category, offline location, camera, dimensions, and EXIF time from ImageCaptureCore dict."""
    meta = meta or {}
    stem = Path(name).stem
    ext = Path(name).suffix.lower()
    dirs = set(_parts_lower(src_str)[:-1])

    make = _clean_text(meta.get('make'))
    model = _clean_text(meta.get('model'))
    software = _clean_text(meta.get('software'))
    comment = _clean_text(meta.get('comment'))
    has_shoot = bool(meta.get('shoot'))
    has_hw = bool(make or model)
    w = int(meta.get('w') or 0)
    h = int(meta.get('h') or 0)
    meta_blob = f'{software} {comment}'.casefold()

    if (dirs & SCREENSHOT_DIRS or SCREENSHOT_NAME_RE.search(stem) or
            'screenshot' in meta_blob or 'screencap' in meta_blob or '截屏' in meta_blob or '截图' in meta_blob):
        cat, camera = CAT_SCREENSHOT, ''
    elif has_shoot or (has_hw and not (dirs & WEB_DIRS)):
        cat, camera = CAT_CAMERA, _format_camera(make, model)
    elif dirs & WEB_DIRS or WEB_NAME_RE.search(stem):
        cat, camera = CAT_WEB, ''
    else:
        pair = (min(w, h), max(w, h)) if w and h else (0, 0)
        is_screen_res = pair in SCREEN_SIZES or (pair[1], pair[0]) in SCREEN_SIZES
        aspect = max(w, h) / max(1, min(w, h)) if w and h else 1.0
        if ext == '.png':
            cat = CAT_SCREENSHOT if (is_screen_res or aspect >= 2.15) else CAT_WEB
        elif ext in ('.webp', '.gif'):
            cat = CAT_WEB
        elif ext in ('.jpg', '.jpeg'):
            cat = CAT_SCREENSHOT if (is_screen_res and not meta.get('dt')) else CAT_WEB
        elif ext in ('.heic', '.heif', '.mpo'):
            cat = CAT_CAMERA if not meta else CAT_OTHER
        else:
            cat = CAT_OTHER
        camera = ''

    lat, lon = meta.get('lat'), meta.get('lon')
    coords = None
    place = '无定位'
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and math.isfinite(lat) and math.isfinite(lon):
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            coords = (round(float(lat), 4), round(float(lon), 4))
            try:
                place = nearest(*coords)
            except Exception:
                place = '有定位 · 未匹配城市'

    exif_ts = None
    dt_str = _clean_text(meta.get('dt'))
    if dt_str:
        try:
            dt = datetime.datetime.strptime(dt_str[:19], '%Y:%m:%d %H:%M:%S')
            subsec = _clean_text(meta.get('subsec'))
            if subsec.isdigit():
                dt = dt.replace(microsecond=int(subsec[:6].ljust(6, '0')))
            exif_ts = dt.timestamp()
        except ValueError:
            pass

    return dict(
        cat=cat, place=place, camera=camera, w=w, h=h, exif_ts=exif_ts,
        lat=coords[0] if coords else None, lon=coords[1] if coords else None,
        meta_ready=True, gps_ver=GPS_VER,
    )


def fix_gps_drift(rows):
    """Correct physically impossible GPS network-location teleports using neighboring photos."""
    fixed = 0
    for _ in range(3):
        located = [r for r in rows.values() if r.get('lat') is not None and r.get('lon') is not None]
        if len(located) < 2:
            break
        segs = []
        for r in located:
            if not segs or distance_km(segs[-1]['lat'], segs[-1]['lon'], r['lat'], r['lon']) > 80:
                segs.append(dict(
                    items=[r], lat=r['lat'], lon=r['lon'],
                    place=r.get('place', ''),
                    t0=r.get('ts', 0), t1=r.get('ts', 0),
                ))
            else:
                s = segs[-1]
                s['items'].append(r)
                s['t1'] = r.get('ts', s['t1'])
        if len(segs) < 2:
            break
        changed = False
        # Pass A: Sandwiched teleports first (same city before & after, impossible jump in between)
        for i in range(1, len(segs) - 1):
            prev_s, s, next_s = segs[i - 1], segs[i], segs[i + 1]
            if distance_km(prev_s['lat'], prev_s['lon'], next_s['lat'], next_s['lon']) <= 80:
                d_prev = distance_km(prev_s['lat'], prev_s['lon'], s['lat'], s['lon'])
                d_next = distance_km(s['lat'], s['lon'], next_s['lat'], next_s['lon'])
                if d_prev >= 150 and d_next >= 150:
                    dt_prev = max(1.0, s['t0'] - prev_s['t1']) / 3600.0
                    dt_next = max(1.0, next_s['t0'] - s['t1']) / 3600.0
                    span = next_s['t0'] - prev_s['t1']
                    if (d_prev / dt_prev > 900) or (d_next / dt_next > 900) or (span <= 6 * 3600):
                        if prev_s['place'] and prev_s['place'] != s['place']:
                            for r in s['items']:
                                r['place'] = prev_s['place']
                                r['lat'] = prev_s['lat']
                                r['lon'] = prev_s['lon']
                                fixed += 1
                            changed = True
        if changed:
            continue
        # Pass B: Brief isolated supersonic spike next to a strong anchor (e.g. album boundary)
        for i, s in enumerate(segs):
            if len(s['items']) > 8 or (s['t1'] - s['t0']) > 300:
                continue
            prev_s = segs[i - 1] if i > 0 else None
            next_s = segs[i + 1] if i + 1 < len(segs) else None
            for nb in (prev_s, next_s):
                if not nb:
                    continue
                strong_anchor = len(nb['items']) >= max(10, len(s['items']) * 3) or (nb['t1'] - nb['t0']) >= 1800
                if not strong_anchor:
                    continue
                dist = distance_km(nb['lat'], nb['lon'], s['lat'], s['lon'])
                gap = max(1.0, (s['t0'] - nb['t1']) if nb is prev_s else (nb['t0'] - s['t1'])) / 3600.0
                if dist >= 250 and (dist / gap) > 1000 and nb['place'] and nb['place'] != s['place']:
                    for r in s['items']:
                        r['place'] = nb['place']
                        r['lat'] = nb['lat']
                        r['lon'] = nb['lon']
                        fixed += 1
                    changed = True
                    break
        if not changed:
            break
    return fixed


def hamming(h1, h2):
    if not h1 or not h2:
        return 64
    return bin(int(h1, 16) ^ int(h2, 16)).count('1')


def color_sim(c1, c2):
    """Histogram intersection similarity in [0.0, 1.0] for two 128-hex color histograms."""
    if not c1 or not c2 or len(c1) != 128 or len(c2) != 128:
        return 0.0
    b1, b2 = bytes.fromhex(c1), bytes.fromhex(c2)
    return sum(a if a < b else b for a, b in zip(b1, b2)) / 255.0


def assign_bursts(rows):
    """Detect consecutive burst / same-scene shots using time + dHash + color histogram."""
    ordered = list(rows.values())
    for r in ordered:
        r.pop('burst', None)
        r.pop('burst_size', None)
        r.pop('burst_index', None)
        r.pop('burst_best', None)

    groups = []
    cur = []
    for r in ordered:
        if not cur:
            cur = [r]
            continue
        first, prev = cur[0], cur[-1]
        dt_prev = r.get('ts', 0) - prev.get('ts', 0)
        dt_first = r.get('ts', 0) - first.get('ts', 0)
        same_cat = r.get('cat') == prev.get('cat')
        h_curr = r.get('dhash')
        p_hash = prev.get('dhash')
        h_first = first.get('dhash')
        has_hashes = bool(h_curr and p_hash and h_first)

        join = False
        if same_cat and dt_prev >= 0:
            if has_hashes:
                ref_rows = [first, prev]
                if len(cur) >= 3:
                    ref_rows.append(cur[len(cur) // 2])
                if len(cur) >= 2 and cur[-2] is not first:
                    ref_rows.append(cur[-2])
                min_d = min(hamming(ref.get('dhash'), h_curr) for ref in ref_rows if ref.get('dhash'))
                c_curr = r.get('chist')
                max_c = max((color_sim(ref.get('chist'), c_curr) for ref in ref_rows if ref.get('chist')), default=0.0) if c_curr else 0.0
                # 1) Continuous shutter burst (<=2s gap)
                if dt_prev <= 2 and dt_first <= 180 and (min_d <= 24 or (max_c >= 0.78 and min_d <= 34)):
                    join = True
                # 2) Rapid multi-shot with camera pan/zoom/movement (<=15s gap)
                elif dt_prev <= 15 and dt_first <= 180 and (min_d <= 20 or (max_c >= 0.78 and min_d <= 32)):
                    join = True
                # 3) Short pause in same scene (<=35s gap, <=5min span)
                elif dt_prev <= 35 and dt_first <= 300 and (min_d <= 19 or (max_c >= 0.84 and min_d <= 26)):
                    join = True
                # 4) Waiting for passersby / re-posing in same scene (<=90s gap, <=5min span)
                elif dt_prev <= 90 and dt_first <= 300 and min_d <= 18:
                    join = True
            else:
                # Direct-read fallback when no visual hash exists yet
                if r.get('cat') == CAT_CAMERA and dt_prev <= 3 and dt_first <= 30:
                    join = True

        if join:
            cur.append(r)
        else:
            if len(cur) >= 2:
                groups.append(cur)
            cur = [r]
    if len(cur) >= 2:
        groups.append(cur)

    for g in groups:
        bid = 'b_' + g[0]['id'][:12]
        best = max(g, key=lambda x: (x.get('sharp', -1), x.get('size', 0)))
        for idx, r in enumerate(g, 1):
            r['burst'] = bid
            r['burst_size'] = len(g)
            r['burst_index'] = idx
            r['burst_best'] = (r is best)
    return len(groups)


class MetaCache:
    """Thread-safe SQLite cache for extracted local image metadata."""
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute('pragma journal_mode=WAL')
        self.db.execute('pragma synchronous=NORMAL')
        self.db.execute('create table if not exists meta(id text primary key, data text)')
        atexit.register(self.close)

    def close(self):
        with self.lock:
            if self.db is not None:
                try:
                    self.db.close()
                except Exception:
                    pass
                self.db = None

    def get(self, k):
        with self.lock:
            row = self.db.execute('select data from meta where id=?', (k,)).fetchone()
        return json.loads(row[0]) if row else None

    def get_all(self):
        with self.lock:
            return {k: json.loads(v) for k, v in self.db.execute('select id, data from meta')}

    def put(self, k, data):
        blob = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
        with self.lock, self.db:
            self.db.execute('insert or replace into meta values (?,?)', (k, blob))

    def put_many(self, pairs):
        if not pairs:
            return
        rows = [(k, json.dumps(data, ensure_ascii=False, separators=(',', ':'))) for k, data in pairs]
        with self.lock, self.db:
            self.db.executemany('insert or replace into meta values (?,?)', rows)
