"""Baidu Netdisk directory OAuth. Never print request URLs or raw exceptions."""
import os,sys,time,secrets,getpass,json,webbrowser,re,warnings
from urllib.parse import urlsplit,urlencode,parse_qs
from urllib.request import Request,HTTPRedirectHandler,build_opener
from urllib.error import HTTPError,URLError
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import PurePosixPath
base='https://pan.baidu.com'
host='127.0.0.1:8787'
uri='http://'+host+'/oauth/callback'
service='ShiguangAlbum.Baidu'
class Stop(Exception): pass
def check(url):
    u=urlsplit(url)
    if u.scheme!='https' or u.username is not None or u.port not in (None,443) or not (u.hostname or '').endswith(('.baidu.com','.baidupcs.com','.bcebos.com')):
        raise Stop('下载域名或协议不在允许范围。')
    return url
class Redirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,h,url):
        raise Stop('拒绝凭证接口跳转。')

last=0
def read(url,limit,part=False):
    global last
    for attempt in range(4):
        time.sleep(max(0,last+1.6-time.monotonic()))
        last=time.monotonic()
        hdr={'User-Agent':'PanSave/1.0 pan.baidu.com','Accept-Encoding':'identity'}
        if part:hdr['Range']='bytes=0-65535'
        try:
            with build_opener(Redirect()).open(Request(check(url),headers=hdr),timeout=35) as r:
                if part and (r.status!=206 or not r.headers.get('Content-Range','').lower().startswith('bytes 0-')):return b''
                data=r.read(limit if part else limit+1)
                return data if len(data)<=limit else b''
        except HTTPError as err:
            if err.code not in (429,500,502,503,504):raise Stop('HTTP %s，请核对授权、路径与应用权限。'%err.code) from None
            pause=err.headers.get('Retry-After','')
            if pause and (not pause.isdigit() or int(pause)>120):raise Stop('平台要求稍后重试，已暂停。')
            time.sleep(max(int(pause or 0),3*2**attempt))
        except (TimeoutError,URLError,ConnectionError):time.sleep(3*2**attempt)
    raise Stop('连接或频控重试耗尽，请稍后再试。')
def api(path,**params):
    obj=json.loads(read(base+path+'?'+urlencode(params),4194304))
    code=str(obj.get('errno') or obj.get('error_code') or obj.get('error') or 0)
    if code!='0':
        if not re.fullmatch('-?[0-9]{1,9}',code):code='OAuth'
        raise Stop('百度返回 '+code+'，检查目录权限、应用设置或重新登录。')
    return obj
def vault():
    from native_store import Store
    try:
        return Store()
    except OSError:
        raise Stop('系统凭据库不可用，可在私人终端使用 --once。') from None
def terminal_keys():
    if not sys.stdin.isatty():
        raise Stop('请在本人电脑的交互式终端运行此命令，不要把密钥发给助手。')
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        ak=getpass.getpass('AppKey (AK)，输入不回显：').strip()
        sk=getpass.getpass('SecretKey (SK)，输入不回显：').strip()
    if not ak or not sk:raise Stop('没有填写完整。')
    return ak,sk

def callback_port(value):
    match=re.fullmatch(r'http://127[.]0[.]0[.]1:([1-9][0-9]{3,4})/oauth/callback',value)
    if not match or not 1024<=int(match[1])<=65535 or int(match[1]) in (8788,18746):
        raise Stop('请使用 http://127.0.0.1:18748/oauth/callback 格式的本机地址，端口不能与服务冲突。')
    return int(match[1])

def authorize(ak,sk,app):
    uri=os.environ.get('SHIGUANG_CALLBACK','http://127.0.0.1:8787/oauth/callback')
    port=callback_port(uri)
    host='127.0.0.1:'+str(port)
    state=secrets.token_urlsafe(32)
    target=base+'/union/oauth/authorize?'+urlencode(dict(client_id=ak,redirect_uri=uri,state=state,show_dir=1))
    result=[]
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup();self.connection.settimeout(5)
        def log_message(self,*args):pass
        def do_GET(self):
            u=urlsplit(self.path);q=parse_qs(u.query)
            if self.headers.get('Host')!=host:return self.send_error(403)
            if u.path=='/start':
                self.send_response(302);self.send_header('Location',target)
            elif u.path=='/oauth/callback' and q.get('state')==[state]:
                result.append(q.get('code',[''])[0]);self.send_response(200)
            else:return self.send_error(403)
            self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer')
            self.end_headers();self.wfile.write(b'Callback received. Check the album app for the final connection status.')
    class Local(HTTPServer):
        def handle_error(self,*args):pass
    try:listener=Local(('127.0.0.1',port),Handler)
    except OSError:raise Stop(f'回调端口 {port} 无法监听，请更换端口并同步更新百度应用设置。') from None
    with listener as server:
        server.timeout=1;start='http://'+host+'/start'
        print('请选择指定目录，仅需应用专属文件夹，15 分钟内完成。如未弹窗，请打开 '+start,flush=True)
        webbrowser.open(start)
        until=time.monotonic()+900
        while not result and time.monotonic()<until:server.handle_request()
    if not result or not result[0]:raise Stop('未授权或已超时。')
    return exchange('code2token',ak,sk,app,code=result[0],redirect_uri=uri,state=state)


def exchange(endpoint,ak,sk,app,**params):
    # Codes and refresh tokens are single-use. Never retry or follow a redirect.
    body=json.dumps(dict(params,client_id=ak,client_secret=sk)).encode()
    req=Request(base+'/xpan/oauth/'+endpoint,data=body,headers={'Content-Type':'application/json','User-Agent':'PanSave/1.0 pan.baidu.com','Accept':'application/json'})
    try:
        with build_opener(Redirect()).open(req,timeout=35) as response:
            obj=json.loads(response.read(65536))
        if any(str(obj.get(k) or 0)!='0' for k in ('errno','error_code','error')):
            raise ValueError
        info=obj.get('data') or obj
        lifetime=int(info['expires_in'])
        token=info['access_token']
        refresh=info.get('refresh_token')
        if not isinstance(token,str) or not token or lifetime<=0:
            raise ValueError
        if refresh is not None and not isinstance(refresh,str):
            raise ValueError
    except HTTPError as e:
        raise Stop(f'百度换取令牌失败（HTTP {e.code}），请返回助手重新连接。') from None
    except Exception:
        raise Stop('百度换取令牌失败，请检查网络、密钥和应用回调后重新登录。') from None
    paths=info.get('authorized_paths')
    if paths is not None and paths!=['/apps/'+app]:
        raise Stop('授权范围与应用不匹配。请核对名称，仅选择应用专属根目录。')
    return dict(app=app,token=token,expires=time.time()+lifetime,refresh=refresh,ak=ak,sk=sk)


def public(record):
    return dict(app=record['app'],token=record['token'],expires=record['expires'],
                renewable=bool(record.get('refresh') and record.get('ak') and record.get('sk')))


def login(app):
    ak,sk=terminal_keys()
    return public(authorize(ak,sk,app))


def save_record(v,record):
    try:
        v.set_password(service,'active',json.dumps(record,ensure_ascii=False))
    except Exception:
        raise Stop('系统凭据库写入失败，请检查权限和容量后重新登录。未写入明文文件。') from None


def session(action,app=None,validate=None):
    # Bind before reading the vault so concurrent processes cannot reuse a refresh token.
    import socket
    v=vault()
    if action=='login':
        if app is None:
            from prompt import credentials
            app,ak,sk=credentials(validate)
        else:
            ak,sk=terminal_keys()
        new=authorize(ak,sk,app)
        if not new.get('refresh'):
            raise Stop('百度没有返回刷新凭证，未覆盖旧授权。请检查目录授权或使用 --once。')
    with socket.socket() as lock:
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            lock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        try:
            lock.bind(('127.0.0.1',8788))
        except OSError:
            raise Stop('凭据正在使用或本机 8788 端口被占用，请稍后再试。') from None
        if action=='login':
            save_record(v,new)
            print('已保存到系统凭据库，后续使用时自动续期。')
            return
        value=v.get_password(service,'active')
        if action=='logout':
            if value:v.delete_password(service,'active')
            print('已清除本机应用密钥和令牌。撤销网盘授权请到百度账户管理操作。')
            return
        if not value:raise Stop('请先运行 login 或使用 --once。')
        record=json.loads(value)
        if action=='get' and public(record)['renewable'] and record['expires']<=time.time()+300:
            # Persist consumption before sending. A crash or lost response must not replay it.
            refresh=record.pop('refresh')
            save_record(v,record)
            record=exchange('refreshtoken',record['ak'],record['sk'],record['app'],refresh_token=refresh)
            if not record.get('refresh') or record['refresh']==refresh:
                raise Stop('没有取得新的刷新凭证，请重新登录。')
            save_record(v,record)
        if action=='get' and record['expires']<=time.time():
            raise Stop('授权已过期，请重新运行 login。')
        return public(record)
