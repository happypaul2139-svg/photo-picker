"""One read-only USB import session. Serialize requests to the phone."""
import subprocess,sys,threading,json,hashlib,atexit,os,queue,time,uuid
from pathlib import Path
from save import Stop

H=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent))
errors={'missing':'未检测到 iPhone。请用数据线连接，解锁并信任这台电脑后重新扫描。',
        'trust':'请解锁 iPhone，允许访问照片并点「信任」，再重新扫描。',
        'multiple':'请只连接一台 iPhone 或 iPad。',
        'read':'无法读取这张照片。请保持手机解锁，确认原片已从 iCloud 下载。',
        'disconnect':'iPhone 已断开或会话失效，请重新连接并扫描。'}

def command(root):
    if sys.platform=='darwin':
        bundled=H/'ImageReader'
        if bundled.is_file() and os.access(bundled,os.X_OK):
            return [str(bundled)]
        src=H/'iphone.m'
        binary=root/('ImageReader-'+hashlib.sha256(src.read_bytes()).hexdigest()[:16])
        if not binary.exists():
            tmp=binary.with_suffix('.tmp')
            try:
                subprocess.run(['/usr/bin/clang','-fobjc-arc','-framework','ImageCaptureCore','-framework',
                                'Foundation',str(src),'-o',str(tmp)],capture_output=True,check=True,timeout=90)
                tmp.replace(binary)
            except (OSError,subprocess.SubprocessError):
                raise Stop('首次连接需要 macOS 命令行开发工具，请检查 Xcode Command Line Tools。') from None
        return [str(binary)]
    if sys.platform=='win32':
        return ['powershell.exe','-NoProfile','-NonInteractive','-STA','-File',str(H/'iphone.ps1')]
    raise Stop('iPhone 数据线读取仅适用于 macOS 和 Windows。')

class Reader:
    def __init__(self):
        self.lock=threading.RLock()
        self.proc=None
        self.session=None
    def close(self):
        with self.lock:
            if self.proc:
                if self.proc.poll() is None:self.proc.kill()
                self.proc.wait()
                self.proc.stdin.close()
                self.proc.stdout.close()
            self.proc=self.session=None
    def answer(self,seconds,stop=None):
        q=queue.Queue()
        def read(stream):
            try:q.put(json.loads(stream.readline()))
            except Exception:q.put({'error':'disconnect'})
        threading.Thread(target=read,args=(self.proc.stdout,),daemon=True).start()
        deadline=time.monotonic()+seconds
        while True:
            if stop and stop.is_set():
                self.close()
                raise Stop('扫描已停止')
            try:
                result=q.get(timeout=.25)
                break
            except queue.Empty:
                if time.monotonic()>deadline:
                    self.close()
                    raise Stop('等待 iPhone 超时，请解锁手机后重新扫描。')
        if result.get('error'):raise Stop(errors.get(result['error'],errors['read']))
        return result
    def start(self,root,stop):
        with self.lock:
            self.close()
            try:
                self.proc=subprocess.Popen(command(root),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
                result=self.answer(300,stop)
                self.session=uuid.uuid4().hex
                return self.session,result
            except BaseException:
                self.close()
                raise
    def metadata(self,session,index,stop=None):
        with self.lock:
            if not self.proc or self.proc.poll() is not None or self.session!=session:raise Stop(errors['disconnect'])
            line=json.dumps(dict(op='meta',index=index))+'\n'
            self.proc.stdin.write(line.encode())
            self.proc.stdin.flush()
            return self.answer(20,stop).get('meta') or {}
    def fetch(self,session,index,folder,size):
        with self.lock:
            if not self.proc or self.proc.poll() is not None or self.session!=session:raise Stop(errors['disconnect'])
            line=json.dumps(dict(index=index,dir=str(folder)))+'\n'
            self.proc.stdin.write(line.encode())
            self.proc.stdin.flush()
            name=self.answer(120)['file']
            path=folder/name
            if not name or Path(name).name!=name or path.is_symlink() or not path.is_file() or path.stat().st_size!=size:
                raise Stop('传输大小不匹配，请将 iPhone 传输设置改为「保留原片」后重试。')
            return path

reader=Reader()
atexit.register(reader.close)
