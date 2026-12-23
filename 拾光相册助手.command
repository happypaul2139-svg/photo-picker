#!/bin/zsh
cd "$(dirname "$0")" || exit
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
for py in python3.14 python3.13 python3.12 python3.11 python3 "$HOME"/.local/share/uv/python/cpython-3.*/bin/python3(N); do
 if "$py" -c 'import tkinter as t,sys;sys.exit(t.TkVersion<8.6)' 2>/dev/null;then exec "$py" launch.py;fi
done
exec python3 launch.py
