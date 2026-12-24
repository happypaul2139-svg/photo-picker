import app as a
import unittest, tempfile, threading, io, urllib.request, hashlib, shutil
from pathlib import Path
from unittest.mock import patch
from PIL import Image

class Import(unittest.TestCase):
    def test_heic(self):
        self.assertIsNotNone(a.pillow_heif)
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp).resolve()
            cache=d/'cache'
            (cache/'thumb').mkdir(parents=True)
            (d/'dest').mkdir()
            with patch.object(a,'P',cache):
                src=d/'fixture.heic'
                image=Image.new('RGB',(1200,800),'#587d62')
                ex=Image.Exif()
                ex[306]='2026:09:01 15:01:00'
                image.save(src,format='HEIF',exif=ex)
                size=src.stat().st_size
                items=[dict(name='IMG_0001.HEIC',index=i,folder=str(i),size=size,date=1788246000-i*100) for i in [0,1]]
                items.append(dict(items[0],name='IMG_0001.MOV'))
                cfg=dict(input='iphone',output='local',dest=str(d/'dest'),year='2026')
                def fetch(session,index,folder,n):
                    self.assertEqual(session,'test')
                    self.assertEqual(n,size)
                    return Path(shutil.copy(src,folder/'file'))
                def metadata(session,index,stop=None):
                    self.assertEqual(session,'test')
                    dt='2026:09:01 15:02:40' if index==0 else '2026:09:01 15:01:00'
                    return dict(lat=30.2741,lon=120.1551,make='Apple',model='iPhone 15 Pro',shoot=True,w=1200,h=800,dt=dt)
                with patch.object(a.reader,'start',return_value=('test',dict(device='phone',items=items))),patch.object(a.reader,'fetch',fetch),patch.object(a.reader,'metadata',metadata):
                    rows,skipped=a.scan(cfg)
                    self.assertEqual(len(rows),2)
                    self.assertEqual(len(set(r['name'] for r in rows.values())),2)
                    r=next(iter(rows.values()))
                    self.assertEqual(r['handle'],1)
                    self.assertEqual(r['cat'],'相机实拍')
                    self.assertEqual(r['place'],'浙江省 · 杭州市')
                    with Image.open(io.BytesIO(a.preview(cfg,r))) as im:
                        self.assertEqual(im.format,'JPEG')
                        self.assertLessEqual(max(im.size),896)
                        self.assertFalse(im.getexif())
                    target=a.Target(cfg)
                    with a.ThreadingHTTPServer(('127.0.0.1',0),a.Handler) as server:
                        a.HOST='127.0.0.1:'+str(server.server_port)
                        a.album=a.Album(rows,d/'test.sqlite',target)
                        threading.Thread(target=server.serve_forever,daemon=True).start()
                        with urllib.request.urlopen('http://'+a.HOST+'/o/'+r['id']) as response:
                            self.assertEqual(Image.open(io.BytesIO(response.read())).size,(1200,800))
                        server.shutdown()
                        a.album.db.close()
                    result=target.send(r,lambda *args:None)
                    self.assertEqual(Path(result['path']).read_bytes(),src.read_bytes())
                    a.copy_album(cfg,rows,str(d/'import'))
                    self.assertEqual(cfg['input'],'folder')
                    self.assertTrue(all(v['src'].read_bytes()==src.read_bytes() for v in rows.values()))
                    self.assertEqual(len(a.scan(cfg)[0]),2)
if __name__=='__main__':unittest.main()
