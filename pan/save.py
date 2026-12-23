"""Upload one explicitly selected local file into a Baidu Netdisk app folder."""
import argparse,hashlib,json,os,re,secrets,sys,time,stat
from pathlib import Path
from urllib.parse import urlencode,urlsplit
from urllib.request import Request,build_opener
from urllib.error import URLError,HTTPError
from http.client import HTTPException
import oauth, retrieve
from oauth import Stop
BLOCK=4*1024*1024
CONTROL='https://pan.baidu.com/rest/2.0/xpan/file'
LOCATE='https://d.pcs.baidu.com/rest/2.0/pcs/file'
def component(name):
    if (not name or name!=name.strip() or name.endswith('.') or name.startswith('.') or
        re.search(r'[\\/:*?"<>|%\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]',name)):
        raise Stop('名称为空、含特殊字符或隐藏文件。请使用普通文件名，不能包含路径。')
    return name
class Conflict(Stop):pass
def parts(folder):
    return [component(p) for p in folder.split('/')] if folder else []
def target(app,name,folder=''):
    path='/apps/'+'/'.join([component(app),*parts(folder),component(name)])
    if len(path.encode())>1000:raise Stop('目标路径过长。')
    return path
def file_info(path):
    if path.is_symlink() or not path.is_file():raise Stop('请选择一个普通本地文件，不能直接选目录或链接。')
    size=path.stat().st_size
    if not size:raise Stop('暂不处理空文件。')
    if size>BLOCK*1024:raise Stop('本版单文件上限为 4 GiB。')
    return size
def md5(data):return hashlib.md5(data,usedforsecurity=False).hexdigest()
def request(url,params,form=None,payload=None):
    headers={'User-Agent':'PanSave/1.0 pan.baidu.com','Accept':'application/json'}
    data=None
    if form is not None:data=urlencode(form).encode('ascii')
    if payload is not None:
        boundary='pan'+secrets.token_hex(18)
        headers['Content-Type']='multipart/form-data; boundary='+boundary
        data=('--'+boundary+'\r\nContent-Disposition: form-data; name="file"; filename="block.bin"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()+payload+('\r\n--'+boundary+'--\r\n').encode()
    req=Request(oauth.check(url)+'?'+urlencode(params),data=data,headers=headers)
    try:
        with build_opener(oauth.Redirect()).open(req,timeout=100) as f:
            obj=json.loads(f.read(2097152))
    except HTTPError as e:raise Stop('HTTP %s，请核对上传权限或稍后重试。'%e.code) from None
    if not isinstance(obj,dict):raise Stop('服务响应格式异常。')
    code=str(obj.get('errno') or obj.get('error_code') or obj.get('error') or 0)
    if code!='0':
        if code=='-8':raise Conflict('同名文件已存在，未覆盖。可换名后再传。')
        hint={'-8':'同名文件已存在，未覆盖。可换名后再传。','-7':'检查应用目录名称和上传权限。','-10':'网盘容量不足。','-6':'请重新登录。','111':'请重新登录。','31061':'文件名冲突，请换名。'}.get(code,'请检查应用权限和服务配额。')
        raise Stop('百度错误 '+(code if re.fullmatch(r'-?\d{1,10}',code) else 'API')+'，'+hint)
    return obj
def locate(params):
    reply=request(LOCATE,dict(params,method='locateupload',appid=250528,upload_version='2.0'))
    for row in reply.get('servers') or []:
        u=urlsplit(row.get('server',''))
        if u.scheme=='https' and re.fullmatch(r'(?:[a-z0-9-]+\.)+(?:pcs\.baidu\.com|baidupcs\.com)(?::443)?',u.netloc) and u.path in ('','/') and not u.query and not u.fragment:
            return 'https://'+u.netloc+'/rest/2.0/pcs/superfile2',time.monotonic()+max(1,min(3600,int(reply.get('expire') or 60))-5)
    raise Stop('没有可信的 HTTPS 上传域名，未传输文件。')
def receipt(obj,path,size):
    if obj.get('path')!=path or str(obj.get('size'))!=str(size) or not str(obj.get('fs_id','')).isdigit() or int(obj['fs_id'])<1 or str(obj.get('isdir',0))!='0':
        raise Stop('服务已响应但回执不完整或不匹配。结果待核对，请勿直接重试。')
    return {'status':'saved','path':path,'bytes':size,'fs_id':str(obj['fs_id'])}
def fingerprint(st):return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns
def ensure_folders(app,folder,token):
    path='/apps/'+component(app)
    for part in parts(folder):
        path+='/'+part
        try:
            obj=request(CONTROL,dict(method='create',access_token=token),form=dict(path=path,isdir=1,rtype=0))
        except Conflict:
            listing=request(CONTROL,dict(method='list',access_token=token,dir=path,start=0,limit=1,folder=0,web=0))
            if not isinstance(listing.get('list'),list):raise Stop('同名项不是可核验的目录。')
            continue
        if obj.get('path')!=path or str(obj.get('isdir'))!='1' or str(obj.get('status',0))!='0':
            raise Stop('目录回执异常，上传已停止。')
def upload(local,app,name,token,folder='',gate=lambda *a:None):
    path=target(app,name,folder);size=file_info(local)
    with local.open('rb') as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size!=size:raise Stop('文件已变化，停止上传。')
        blocks=[md5(buf) for buf in iter(lambda:f.read(BLOCK),b'')]
        def unchanged():
            if fingerprint(os.fstat(f.fileno()))!=fingerprint(st) or fingerprint(local.stat())!=fingerprint(st):raise Stop('文件已变化，停止上传。')
        unchanged()
        fields=dict(path=path,size=size,isdir=0,rtype=0,block_list=json.dumps(blocks,separators=(',',':')))
        auth=dict(access_token=token)
        gate()
        ensure_folders(app,folder,token)
        gate()
        pre=request(CONTROL,dict(auth,method='precreate'),form=dict(fields,autoinit=1))
        if str(pre.get('return_type'))=='2' or pre.get('fs_id'):
            return receipt(pre.get('info') or pre,path,size)
        if pre.get('path',path)!=path or not pre.get('uploadid'):raise Stop('预上传未返回匹配的任务。')
        need=pre.get('block_list')
        if need==[]:need=[0]
        if not isinstance(need,list) or not all(type(i) is int and 0<=i<len(blocks) for i in need) or len(set(need))!=len(need):raise Stop('分片序号异常。')
        params=dict(auth,path=path,uploadid=pre['uploadid'])
        expires=0
        for idx in need:
            unchanged();f.seek(idx*BLOCK);data=f.read(BLOCK)
            if md5(data)!=blocks[idx]:raise Stop('文件内容发生变化。')
            for retry in range(3):
                try:
                    gate()
                    if time.monotonic()>=expires:url,expires=locate(params)
                    res=request(url,dict(params,method='upload',type='tmpfile',partseq=idx),payload=data)
                    break
                except (TimeoutError,URLError,HTTPException,ConnectionError):
                    if retry==2:raise Stop('网络中断，未提交合并。') from None
                    expires=0;time.sleep(2**(retry+1))
            if res.get('md5')!=blocks[idx]:raise Stop('分片回执不匹配，未提交合并。')
            print('已校验分片 %d / %d'%(idx+1,len(blocks)),file=sys.stderr,flush=True)
        unchanged()
        gate("commit")
        try:
            obj=request(CONTROL,dict(auth,method='create'),form=dict(fields,uploadid=pre['uploadid']))
        except Stop:raise
        except Exception:raise Stop('合并结果未知，请先检查应用目录，不要自动重复上传。') from None
        return receipt(obj,path,size)
def main():
    cli=argparse.ArgumentParser(description='百度网盘随存随取 · 应用内读写，同名停止')
    sub=cli.add_subparsers(dest='action',required=True)
    for op in ['check','logout','status']:sub.add_parser(op)
    sub.add_parser('login').add_argument('--app',help='在私人终端隐藏输入密钥，省略则弹出本机配置窗口')
    for op in ('plan','send'):
        p=sub.add_parser(op);p.add_argument('file',type=Path);p.add_argument('--folder',default='',help='应用下相对路径，例如 旅行/云南');p.add_argument('--name');p.add_argument('--app')
        if op=='send':p.add_argument('--once',action='store_true')
    retrieve.arguments(sub)
    args=cli.parse_args()
    if args.action in ('list','find','get','read'):return retrieve.run(args,component,parts)
    if args.action=='check':
        print('Python',sys.version.split()[0])
        try:
            import tkinter
            print('已安装 Tk 模块，弹窗需要本机桌面。')
        except ImportError:print('缺少 Tk，可用 login --app 在私人终端配置。')
        try:oauth.vault();print('检测到系统凭据库后端。')
        except Exception:print('未检测到支持的凭据库，可在个人终端使用 --once。')
        return
    if args.action=='login':return oauth.session('login',component(args.app) if args.app is not None else None,component)
    if args.action=='logout':return oauth.session('logout')
    if args.action=='status':
        info=oauth.session('status')
        remaining=max(0,int((info['expires']-time.time())/60))
        mode='使用时自动续期' if info['renewable'] else '无刷新凭证，请重新配置以启用续期'
        print('本地记录剩余约 %d 分钟，目标 /apps/%s，%s'%(remaining,component(info['app']),mode))
        return
    name=component(args.name or args.file.name);size=file_info(args.file)
    if args.action=='plan':
        folder=args.app or oauth.session('status')['app']
        print(json.dumps(dict(status='preview',path=target(folder,name,args.folder),bytes=size,parts=(size+BLOCK-1)//BLOCK),ensure_ascii=False));return
    if args.once:
        if not args.app:raise Stop('--once 需要 --app 应用名称。')
        target(args.app,name,args.folder);info=dict(oauth.login(args.app),app=args.app)
    else:
        info=oauth.session('get')
        if args.app and info['app']!=args.app:raise Stop('当前应用与指定目标不一致。')
    print(json.dumps(upload(args.file,info['app'],name,info['token'],args.folder),ensure_ascii=False))
if __name__=='__main__':
    try:main()
    except Stop as e:sys.exit(str(e))
    except KeyboardInterrupt:sys.exit('操作已中止，请核对网盘。')
    except ImportError:sys.exit('本机组件不可用，请检查安装是否完整。')
    except Exception as e:sys.exit('操作未确认完成（'+type(e).__name__+'）。请检查网络、端口、授权和目标目录。')
