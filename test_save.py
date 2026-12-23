import sys,tempfile,json,unittest,io
from pathlib import Path
from unittest.mock import patch,MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[0]/'pan'))
import save as s
class Test(unittest.TestCase):
 def setUp(self):
  self.dir=tempfile.TemporaryDirectory();self.addCleanup(self.dir.cleanup)
  self.p=Path(self.dir.name)/'纪念 + 图.jpg';self.p.write_bytes(b'hello')
  self.host='https://c3.pcs.baidu.com';self.path='/apps/随手存/'+self.p.name
  self.n=0;self.seq=[]
 def fake(self,url,params,form=None,payload=None):
  m=params['method'];self.seq.append(m)
  if m in ('precreate','create'):
   self.assertEqual(form['rtype'],0);self.assertEqual(form['path'],self.path)
   if m=='precreate':
    self.blocks=json.loads(form['block_list']);return {'uploadid':'m','block_list':list(range(len(self.blocks))) if len(self.blocks)>1 else []}
   return dict(fs_id=22,path=self.path,size=self.p.stat().st_size)
  if m=='locateupload':return {'servers':[{'server':self.host}],'expire':60}
  self.assertEqual(m,'upload');self.assertEqual(self.blocks[params['partseq']],s.md5(payload));self.n+=len(payload)
  return {'md5':s.md5(payload)}
 def go(self,fn=None):
  with patch.object(s,'request',side_effect=fn or self.fake):return s.upload(self.p,'随手存',self.p.name,'fake')
 def test_one(self):
  self.assertEqual(self.go()['bytes'],5);self.assertEqual(self.n,5)
 def test_big(self):
  self.p.write_bytes(b'1'*s.BLOCK+b'2')
  self.assertEqual(self.go()['bytes'],self.n);self.assertEqual(self.seq.count('upload'),2)
 def test_host(self):
  self.host='https://pcs.baidu.com.invalid.net'
  with self.assertRaises(s.Stop):self.go()
  self.assertEqual(self.n,0)
 def test_integrity(self):
  def corrupt(*a,**kw):
   if a[1]['method']=='upload':return {'md5':'wrong'}
   return self.fake(*a,**kw)
  with self.assertRaises(s.Stop):self.go(corrupt)
  self.assertNotIn('create',self.seq)
 def test_collision(self):
  a=MagicMock();a.open.return_value.__enter__.return_value.read.return_value=b'{"errno":-8}'
  with patch.object(s,'build_opener',return_value=a),self.assertRaisesRegex(s.Stop,'未覆盖'):s.upload(self.p,'随手存',self.p.name,'fake')
  self.assertEqual(a.open.call_count,1)
 def test_path(self):
  for bad in ['','..','/etc','../x','\\etc','%2fetc','x\ny','.env']:
   with self.assertRaises(s.Stop):s.target('随手存',bad)
 def test_timeout(self):
  def timeout(*a,**kw):
   obj=self.fake(*a,**kw)
   if a[1]['method']=='create':raise TimeoutError
   return obj
  with self.assertRaisesRegex(s.Stop,'未知'):self.go(timeout)
  self.assertEqual(self.seq.count('create'),1)
 def test_receipt(self):
  with self.assertRaises(s.Stop):s.receipt(dict(path='x',fs_id=2,size=1),'x',2)
 def test_modify(self):
  def mod(*a,**kw):
   obj=self.fake(*a,**kw)
   if a[1]['method']=='upload':self.p.write_bytes(b'changed')
   return obj
  with self.assertRaises(s.Stop):self.go(mod)
  self.assertNotIn('create',self.seq)
 def test_subfolder(self):
  self.path='/apps/随手存/旅行/云南/'+self.p.name
  created=[]
  def mkdir(url,params,form=None,payload=None):
   if form and form.get('isdir')==1:
    self.assertEqual(form['rtype'],0);created.append(form['path'])
    if len(created)==1:raise s.Conflict('already exists')
    return dict(path=created[-1],isdir=1)
   if params['method']=='list':return {'list':[]}
   return self.fake(url,params,form,payload)
  with patch.object(s,'request',side_effect=mkdir):
   self.assertEqual(s.upload(self.p,'随手存',self.p.name,'fake','旅行/云南')['path'],self.path)
  self.assertEqual(created,['/apps/随手存/旅行','/apps/随手存/旅行/云南'])
 def test_invalid_folder(self):
  for folder in ['/root','a//b','a/../b','a/','a/%2F','a/.','a\\b']:
   with self.assertRaises(s.Stop):s.target('随手存','x.png',folder)
if __name__=='__main__':unittest.main()
