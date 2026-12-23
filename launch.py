import sys,os,subprocess,urllib.request,json,webbrowser
from pathlib import Path
H=Path(__file__).resolve().parent
if sys.version_info < (3,9):sys.exit('Python 3.9+ required')
try:
    with urllib.request.urlopen('http://127.0.0.1:18746/job',timeout=1) as response:
        if 'active' in json.load(response):
            webbrowser.open('http://127.0.0.1:18746/')
            sys.exit()
except Exception:pass
python=sys.executable
try:import PIL,pillow_heif,geonamescache
except ImportError:
    env=Path.home()/'.shiguang-album'/'runtime'
    if not (env/'pyvenv.cfg').exists():
        subprocess.run([python,'-m','venv',str(env)],check=True)
    python=str(env/('Scripts/python.exe' if os.name=='nt' else 'bin/python'))
    if subprocess.call([python,'-c','import PIL,pillow_heif,geonamescache'],stderr=subprocess.DEVNULL):
        print('首次启动，正在为本机独立环境安装 图片组件和离线地名库。',flush=True)
        subprocess.run([python,'-m','pip','install','Pillow>=11.3','pillow-heif>=0.22','geonamescache>=3'],check=True)
os.execl(python,python,str(H/'app.py'))
