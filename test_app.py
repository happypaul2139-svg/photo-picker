import app as a, tempfile, time, threading
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright
from PIL import Image, ImageDraw


def make_camera_photo(path, dt_str, color, sharp=True, gps=None):
    im = Image.new('RGB', (1200, 800), color)
    draw = ImageDraw.Draw(im)
    # Draw consistent scene shapes so burst shots share a similar dHash
    draw.rectangle([100, 100, 500, 600], fill=(220, 200, 180))
    draw.ellipse([650, 180, 1050, 580], fill=(40, 120, 90))
    if sharp:
        for i in range(120, 480, 12):
            draw.line([(i, 120), (i, 580)], fill=(30, 30, 30), width=2)
    ex = Image.Exif()
    ex[271] = 'Apple'
    ex[272] = 'iPhone 15 Pro'
    ex[306] = dt_str
    ex.get_ifd(34665)[36867] = dt_str
    ex.get_ifd(34665)[33437] = 1.78
    if gps:
        lat, lon = gps
        g = ex.get_ifd(34853)
        g[1] = 'N' if lat >= 0 else 'S'
        g[2] = (int(abs(lat)), int((abs(lat) % 1) * 60), 0.0)
        g[3] = 'E' if lon >= 0 else 'W'
        g[4] = (int(abs(lon)), int((abs(lon) % 1) * 60), 0.0)
    im.save(path, format='JPEG', exif=ex, quality=92)


with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    root = Path(d)
    a.P = root / 'state'
    (a.P / 'thumb').mkdir(parents=True)
    src = root / 'source'
    src.mkdir()

    # 1) 3-shot burst in Hangzhou (camera photo + GPS)
    make_camera_photo(src / 'IMG_0001.jpg', '2025:05:01 10:00:01', (90, 130, 170), sharp=False, gps=(30.2741, 120.1551))
    make_camera_photo(src / 'IMG_0002.jpg', '2025:05:01 10:00:02', (92, 132, 172), sharp=True, gps=(30.2741, 120.1551))
    make_camera_photo(src / 'IMG_0003.jpg', '2025:05:01 10:00:03', (88, 128, 168), sharp=False, gps=(30.2741, 120.1551))

    # 2) Standalone camera photo in Beijing
    make_camera_photo(src / 'IMG_0010.jpg', '2025:05:02 15:00:00', (180, 110, 80), sharp=True, gps=(39.9042, 116.4074))

    # 3) Screenshot (PNG + screenshot name, no camera EXIF)
    shot = Image.new('RGB', (1179, 2556), (245, 245, 245))
    shot.save(src / 'Screenshot_20250503.png', format='PNG')

    # 4) Web image (JPEG without camera EXIF, WeChat naming)
    web = Image.new('RGB', (800, 600), (120, 160, 200))
    web.save(src / 'mmexport1746200000000.jpg', format='JPEG')

    dst = root / 'dest'
    srv = a.ThreadingHTTPServer(('127.0.0.1', 0), a.Handler)
    a.HOST = '127.0.0.1:' + str(srv.server_port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    b = pw.chromium.launch()
    p = b.new_page()
    errors = []
    p.on('pageerror', lambda e: errors.append(str(e)))
    p.on('dialog', lambda x: x.accept())
    p.set_default_timeout(9000)

    p.goto('http://' + a.HOST)
    # Verify DeepSeek UI is completely removed
    assert p.locator('#token').count() == 0
    assert p.locator('#mode').count() == 0
    assert p.locator('#process').count() == 0

    # Verify Baidu Netdisk persistent connection status UI
    pan_rec = {'app': '拾光测试', 'token': 'secret-tok', 'expires': time.time() + 3600, 'renewable': True}
    pan_connected = [True]

    def mock_pan_session(action, *args, **kwargs):
        if action == 'logout':
            pan_connected[0] = False
            return None
        if not pan_connected[0]:
            raise a.save.Stop('请先运行 login 或使用 --once。')
        return dict(pan_rec)

    with patch.object(a.oauth, 'session', side_effect=mock_pan_session):
        p.select_option('#output', 'pan')
        p.wait_for_selector('#panState.ok:has-text("已连接百度网盘")')
        assert '拾光测试' in p.inner_text('#remotePath')
        assert p.is_visible('#logoutPan')
        p.click('#logoutPan')
        p.wait_for_selector('#panState:has-text("尚未连接百度网盘")')
        assert not p.is_visible('#logoutPan')
        p.select_option('#output', 'local')
    print('Baidu Netdisk connected status UI OK')

    p.fill('#source', str(src))
    p.fill('#dest', str(dst))
    p.click('#scan')

    # 6 total photos, with 3 collapsed into 1 burst card => 4 cards on main grid!
    p.wait_for_selector('.burst-card')
    assert p.locator('#grid .card').count() == 4, f"Expected 4 cards (1 burst + 3 singles), got {p.locator('#grid .card').count()}"
    assert '连拍 3 张' in p.locator('.burst-card').inner_text()
    print('Burst collapsed OK:', p.inner_text('#total'))

    # Open burst modal and pick the recommended sharpest photo (IMG_0002.jpg)
    a.album.grace = .1
    p.locator('.burst-card .pic').click()
    p.wait_for_selector('#burstModal[open]')
    assert p.locator('#burstGrid .card').count() == 3
    assert p.locator('#burstGrid .rec-pill').count() == 1
    p.click('#burstPickBest')
    p.wait_for_selector('#burstGrid .done')
    assert (dst / 'IMG_0002.jpg').read_bytes() == (src / 'IMG_0002.jpg').read_bytes()
    assert not (dst / 'IMG_0001.jpg').exists()
    p.click('#burstClose')
    p.wait_for_selector('.burst-action:has-text("已同步 1 / 3")')
    print('Burst pick & sync OK')

    # Unfold bursts and verify all 6 individual cards show up
    p.click('#foldBurst')
    assert p.locator('#grid .card').count() == 6
    p.click('#foldBurst')
    assert p.locator('#grid .card').count() == 4

    # Category filter: 截图
    p.select_option('#cat', '截图')
    assert p.locator('#grid .card').count() == 1
    assert '截图' in p.locator('#grid .card').inner_text()

    # Category filter: 网络图片
    p.select_option('#cat', '网络图片')
    assert p.locator('#grid .card').count() == 1
    assert '网络图片' in p.locator('#grid .card').inner_text()

    # Category filter: 相机实拍
    p.select_option('#cat', '相机实拍')
    assert p.locator('#grid .card').count() == 2  # 1 Hangzhou burst + 1 Beijing single

    # Region filter: 北京市
    p.select_option('#cat', '')
    p.select_option('#place', '北京市')
    assert p.locator('#grid .card').count() == 1
    assert '北京市' in p.locator('#grid .card').inner_text()

    # Region filter: Hangzhou (浙江省 · 杭州市)
    p.select_option('#place', '浙江省 · 杭州市')
    assert p.locator('#grid .card').count() == 1
    assert p.locator('#grid .burst-card').count() == 1
    print('Category & Region filters OK')

    # Reset filters, test reload persistence and unpick
    p.select_option('#place', '')
    p.reload()
    p.wait_for_selector('.burst-card')
    assert not p.is_visible('#setup')

    # Unpick IMG_0002.jpg from inside burst modal
    p.locator('.burst-card .pic').click()
    p.wait_for_selector('#burstGrid .done')
    p.locator('#burstGrid .done').first.click()
    time.sleep(.4)
    assert not (dst / 'IMG_0002.jpg').exists() and (src / 'IMG_0002.jpg').exists()
    p.click('#burstClose')

    # Test Android USB direct read + live metadata classification
    p.click('#settings')
    p.select_option('#input', 'usb')

    def mockadb(*args):
        if 'get-serialno' in args:
            return b'test'
        if 'content query' in args[-1]:
            return f"Row: 0 _size={(src / 'IMG_0010.jpg').stat().st_size}, datetaken=1746169200000, date_modified=1746169200, _data=/storage/emulated/0/DCIM/Camera/phone.jpg".encode()
        time.sleep(0.55)
        return (src / 'IMG_0010.jpg').read_bytes()

    with patch.object(a, 'adb', mockadb):
        p.click('#scan')
        p.wait_for_selector('#copyBox:not([hidden])')
        p.wait_for_selector('img[alt="phone.jpg"]')
        # Region is already resolved upfront by scan()!
        assert '北京市' in p.locator('#place').inner_text()
        p.wait_for_selector('.pill:has-text("北京市")')
        a.album.grace = .1
        p.locator('.meta input').first.check()
        p.wait_for_selector('.done')
        assert (dst / 'phone.jpg').read_bytes() == (src / 'IMG_0010.jpg').read_bytes()
    print('USB direct read + live region update OK')

    assert not errors, f'JS errors: {errors}'

    # Test copy mode UI progress bar + fast incremental import
    backup = root / 'backup_ui'
    p.click('#settings')
    p.select_option('#input', 'copy')
    p.fill('#archive', str(backup))

    cat_calls = []

    def mockadb_inc(*args):
        if 'get-serialno' in args:
            return b'test_inc'
        if 'content query' in args[-1]:
            lines = [
                f"Row: 0 _size={(src / 'IMG_0010.jpg').stat().st_size}, datetaken=1746169200000, date_modified=1746169200, _data=/storage/emulated/0/DCIM/Camera/phone1.jpg",
            ]
            if len(cat_calls) >= 1:
                lines.append(
                    f"Row: 1 _size={(src / 'IMG_0002.jpg').stat().st_size}, datetaken=1746064802000, date_modified=1746064802, _data=/storage/emulated/0/DCIM/Camera/phone2.jpg"
                )
            return '\n'.join(lines).encode()
        cat_calls.append(args[-1])
        time.sleep(0.45)  # Give frontend time to poll and render the live progress bar
        if 'phone1.jpg' in args[-1]:
            return (src / 'IMG_0010.jpg').read_bytes()
        return (src / 'IMG_0002.jpg').read_bytes()

    with patch.object(a, 'adb', mockadb_inc):
        p.click('#scan')
        p.wait_for_selector('#copyBox:not([hidden])')
        p.wait_for_selector('img[alt="phone1.jpg"]')
        assert (backup / 'phone1.jpg').read_bytes() == (src / 'IMG_0010.jpg').read_bytes()
        assert len(cat_calls) == 1
        assert '已复制 1 张' in p.inner_text('#scanInfo')

        # Incremental import: phone1 already exists (should skip without adb cat!), only phone2 is copied
        p.click('#settings')
        p.select_option('#input', 'copy')
        assert p.input_value('#archive') == str(backup)
        p.click('#scan')
        p.wait_for_selector('#copyBox:not([hidden])')
        p.wait_for_selector('img[alt="phone2.jpg"]')
        assert (backup / 'phone2.jpg').read_bytes() == (src / 'IMG_0002.jpg').read_bytes()
        assert len(cat_calls) == 2, f'Expected only phone2 to be fetched via adb cat, got {cat_calls}'
        assert '新增 1 张，跳过已有 1 张' in p.inner_text('#scanInfo')
    print('Copy progress bar & fast incremental import OK')

    assert not errors, f'JS errors: {errors}'
    b.close()
    srv.shutdown()

    # Verify fast resume does NOT re-read/re-open already copied files and protects foreign files
    cfg = dict(input='usb', device='test_inc', output='local', dest=str(dst), year='')
    prev_calls = len(cat_calls)
    with patch.object(a, 'adb', mockadb_inc):
        rows = a.scan(cfg)[0]
        stats = a.copy_album(cfg, rows, str(backup))
    assert stats == dict(copied=0, skipped=2), f'Unexpected stats: {stats}'
    assert len(cat_calls) == prev_calls
    copied_row = next(r for r in rows.values() if r['name'] == 'phone1.jpg')
    assert copied_row['cat'] == '相机实拍'
    assert copied_row['place'] == '北京市'

    # Foreign file with same name must still be rejected
    foreign_dir = root / 'foreign'
    foreign_dir.mkdir()
    (foreign_dir / 'phone1.jpg').write_bytes(b'untrusted')
    cfg2 = dict(input='usb', device='test_inc', output='local', dest=str(dst), year='')
    with patch.object(a, 'adb', mockadb_inc):
        rows2 = a.scan(cfg2)[0]
        try:
            a.copy_album(cfg2, rows2, str(foreign_dir))
            raise AssertionError('Should refuse overwriting foreign file')
        except a.save.Stop as e:
            assert '未覆盖' in str(e)
    print('ALL TESTS PASSED')
