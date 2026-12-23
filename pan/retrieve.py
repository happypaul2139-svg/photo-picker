"""List, search, read small text files or fetch one application file."""
import time, json, hashlib, os, tempfile
from collections import deque
from urllib.parse import urlsplit, urlencode
from urllib.request import HTTPRedirectHandler, build_opener, Request
from pathlib import Path
import oauth
from oauth import Stop

def arguments(sub):
    for action in ('list','find','read','get'):
        parser=sub.add_parser(action)
        parser.add_argument('--app')
        parser.add_argument('--once',action='store_true')
        if action in ('list','find'):
            parser.add_argument('--folder',default='')
            parser.add_argument('--limit',type=int,default=50)
            if action=='find':parser.add_argument('keyword')
        else:
            parser.add_argument('remote')
            if action=='get':parser.add_argument('--out',type=Path,required=True)

def children(folder,token):
    seen=set()
    for start in range(0,100000,100):
        rows=oauth.api('/rest/2.0/xpan/file',method='list',access_token=token,dir=folder,
                       start=start,limit=100,order='time',desc=1,folder=0,web=0).get('list')
        if not isinstance(rows,list):raise Stop('目录响应异常。')
        for row in rows:
            path=row['path']
            parent,_,name=path.rpartition('/')
            if parent!=folder or name in ('','.','..') or '\\' in name or path in seen:
                raise Stop('目录含异常或重复条目，已停止。')
            seen.add(path)
            yield dict(path=path,folder=bool(int(row['isdir'])),bytes=int(row.get('size',0)),fs_id=int(row['fs_id']))
        if len(rows)<100:return
    raise Stop('单目录过大，请缩小搜索范围。')

def browse(root,folder,token,query,limit):
    queue=deque([folder]);items=[];visited=0
    while queue and visited<200:
        current=queue.popleft();visited+=1
        for item in children(current,token):
            path=item['path']
            if query is not None:
                if item['folder']:queue.append(path)
                if query.casefold() not in path.rsplit('/',1)[1].casefold():continue
            items.append(dict(path=path[len(root)+1:],directory=item['folder'],bytes=item['bytes']))
            if len(items)>=limit:return dict(items=items,complete=False)
    return dict(items=items,complete=not queue)

class FileRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return super().redirect_request(req,fp,code,msg,headers,oauth.check(newurl))

def fetch(path,token,out=None):
    entry=next((x for x in children(path.rsplit('/',1)[0],token) if x['path']==path and not x['folder']),None)
    if not entry:raise Stop('该应用目录中未找到指定文件。')
    size=entry['bytes']
    if out is None and (size>256*1024 or Path(path).suffix.lower() not in {'.md','.txt','.csv','.json','.log','.rst','.tsv'}):
        raise Stop('read 仅支持 256 KiB 内的常用文本，请改用 get 下载。')
    if size<0 or size>4*1024**3:raise Stop('文件大小超出支持范围。')
    if out is not None:
        if not out.parent.is_dir() or os.path.lexists(out):raise Stop('请指定已有本地目录下的新文件名，不会覆盖。')
    rows=oauth.api('/rest/2.0/xpan/multimedia',method='filemetas',access_token=token,
                   fsids=json.dumps([entry['fs_id']]),dlink=1).get('list') or []
    if len(rows)!=1:raise Stop('未取得文件信息，请检查下载权限。')
    m=rows[0]
    if m.get('path')!=path or int(m['fs_id'])!=entry['fs_id'] or int(m['size'])!=size:
        raise Stop('文件元数据不一致，已停止。')
    url=oauth.check(m.get('dlink','').replace('http://','https://',1))
    if urlsplit(url).hostname not in ('pan.baidu.com','d.pcs.baidu.com'):raise Stop('下载入口不符合预期。')
    req=Request(url+('&' if '?' in url else '?')+urlencode({'access_token':token}),
                headers={'User-Agent':'PanPocket/1.1 pan.baidu.com','Accept-Encoding':'identity'})
    tmp=None;raw=bytearray();digest=hashlib.sha256()
    try:
        with build_opener(FileRedirect()).open(req,timeout=60) as stream:
            if stream.status!=200:raise Stop('未取得完整文件。')
            if out is not None:tmp=tempfile.NamedTemporaryFile(dir=out.parent,delete=False)
            count=0
            while count<=size:
                buf=stream.read(min(262144,size-count+1))
                if not buf:break
                count+=len(buf);digest.update(buf)
                if tmp:tmp.write(buf)
                else:raw.extend(buf)
            if count!=size:raise Stop('实际大小不符，未保存。')
        if tmp:
            tmp.close()
            try:os.link(tmp.name,out)
            except OSError:raise Stop('目标已存在或磁盘不支持安全落盘。请换用本机磁盘和新文件名。') from None
            return dict(status='downloaded',local=str(out),bytes=size,sha256=digest.hexdigest())
        if b'\0' in raw:raise Stop('内容可能为二进制，请用 get。')
        try:return dict(status='read',bytes=size,untrusted_text=raw.decode('utf-8-sig'))
        except UnicodeError:raise Stop('文件不是 UTF-8 文本，请用 get。') from None
    finally:
        if tmp:
            tmp.close()
            os.unlink(tmp.name)

def run(args,component,parts):
    if args.action in ('list','find'):
        rel=parts(args.folder)
        if not 1<=args.limit<=500:raise Stop('limit 需在 1–500 之间。')
        if args.action=='find' and not args.keyword.strip():raise Stop('请提供关键词。')
    else:
        rel=parts(args.remote)
        if not rel:raise Stop('请提供相对文件路径。')
    if args.once:
        if not args.app:raise Stop('请提供 --app。')
        info=dict(oauth.login(args.app),app=args.app)
    else:info=oauth.session('get')
    if args.app and args.app!=info['app']:raise Stop('当前授权应用不匹配。')
    root='/apps/'+component(info['app']);path='/'.join([root,*rel])
    if args.action in ('list','find'):
        result=browse(root,path,info['token'],getattr(args,'keyword',None),args.limit)
    else:result=fetch(path,info['token'],getattr(args,'out',None))
    print(json.dumps(result,ensure_ascii=False))
