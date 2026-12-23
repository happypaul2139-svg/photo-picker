"""Local-only setup dialog. No fields are passed through command arguments."""
from oauth import Stop, callback_port
import os,socket
from pathlib import Path


def credentials(validate):
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
    except Exception:
        raise Stop('无法启动本机窗口。请检查 Tk 和桌面环境，或在私人终端使用 login --app 应用名。') from None
    root.title('拾光相册助手 · 本机配置')
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=24)
    frame.grid()
    ttk.Label(frame, text='连接自己的百度网盘应用', font=('', 16, 'bold')).grid(
        row=0, columnspan=2, sticky='w', pady=(0, 12))
    fields = []
    for i, label in enumerate(('应用名称', 'App Key', 'Secret Key'), 1):
        ttk.Label(frame, text=label).grid(row=i, column=0, sticky='w', padx=(0, 14))
        field = ttk.Entry(frame, width=36, show='*' if i > 1 else '', exportselection=False)
        field.grid(row=i, column=1, pady=5)
        fields.append(field)
    ttk.Label(frame,text='回调地址').grid(row=4,column=0,sticky='w')
    callback=ttk.Entry(frame,width=40)
    callback.grid(row=4,column=1,sticky='ew',pady=5)
    callback.insert(0,os.getenv('SHIGUANG_CALLBACK','http://127.0.0.1:8787/oauth/callback'))
    def copy():
        root.clipboard_clear()
        root.clipboard_append(callback.get().strip())
        error.configure(text='已复制，请在百度应用的授权设置中保存相同地址。')
    ttk.Button(frame,text='复制地址',command=copy).grid(row=4,column=2,padx=5)
    ttk.Label(frame,text='请将此地址完整填入百度开放平台的应用授权设置。').grid(row=5,columnspan=3,sticky='w')
    ttk.Label(frame, text='将打开百度授权页。成功后，应用密钥和令牌会保存到\n本机系统凭据库，并替换本机旧授权。仅在私人电脑使用。').grid(
        row=6, columnspan=2, sticky='w', pady=(12, 0))
    error = ttk.Label(frame, foreground='#bb3322',wraplength=440)
    error.grid(row=7, columnspan=2, sticky='w', pady=6)
    result = []

    def submit(event=None):
        name, ak, sk = (field.get().strip() for field in fields)
        try:
            validate(name)
        except Stop:
            return error.configure(text='请填写应用名称，不要填写路径。')
        if not ak or not sk:
            return error.configure(text='请填入两项应用密钥。')
        uri=callback.get().strip()
        try:
            port=callback_port(uri)
            with socket.socket() as sock:sock.bind(('127.0.0.1',port))
        except Stop as exc:return error.configure(text=str(exc))
        except OSError:return error.configure(text=f'端口 {port} 已占用，请修改端口并更新百度应用设置。')
        os.environ['SHIGUANG_CALLBACK']=uri
        if os.getenv('SHIGUANG_CONFIG'):
            (Path(os.environ['SHIGUANG_CONFIG'])/'callback.txt').write_text(uri)
        result.extend((name, ak, sk))
        root.destroy()

    ttk.Button(frame, text='取消', command=root.destroy).grid(row=8, column=0)
    ttk.Button(frame, text='继续授权', command=submit).grid(row=8, column=1, sticky='e')
    root.bind('<Return>', submit)
    root.bind('<Escape>', lambda event: root.destroy())
    fields[0].focus_set()
    root.mainloop()
    if not result:
        raise Stop('已取消，未修改本机授权。')
    return result
