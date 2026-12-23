"""OS credentials via standard library only. Never pass secrets as CLI arguments."""
import ctypes as c
import shutil
import subprocess
import sys


class Mac:
    def __init__(self):
        self.sec = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
        self.cf = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.cf.CFRelease.argtypes = [c.c_void_p]
        self.cf.CFRelease.restype = None

    def operate(self, service, user, action, value=None):
        service, user = service.encode(), user.encode()
        args = (None, len(service), service, len(user), user)
        size, data, item = c.c_uint32(), c.c_void_p(), c.c_void_p()
        sec = self.sec
        code = sec.SecKeychainFindGenericPassword(*args, c.byref(size), c.byref(data), c.byref(item))
        if code == -25300:
            if action != 'set':
                return None
            raw = value.encode()
            code = sec.SecKeychainAddGenericPassword(*args, len(raw), raw, None)
            if code:
                raise OSError(code)
            return
        if code:
            raise OSError(code)
        try:
            if action == 'get':
                return c.string_at(data, size.value).decode()
            if action == 'delete':
                code = sec.SecKeychainItemDelete(item)
            else:
                raw = value.encode()
                code = sec.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
            if code:
                raise OSError(code)
        finally:
            sec.SecKeychainItemFreeContent(None, data)
            self.cf.CFRelease(item)


class Credential(c.Structure):
    _fields_ = [('flags', c.c_uint32), ('kind', c.c_uint32), ('target', c.c_wchar_p),
                ('comment', c.c_wchar_p), ('time', c.c_uint32 * 2), ('size', c.c_uint32),
                ('blob', c.c_void_p), ('persist', c.c_uint32), ('count', c.c_uint32),
                ('attributes', c.c_void_p), ('alias', c.c_wchar_p), ('user', c.c_wchar_p)]


class Windows:
    def operate(self, service, user, action, value=None):
        api = c.WinDLL('Advapi32', use_last_error=True)
        entry = c.POINTER(Credential)()
        if action == 'set':
            raw = value.encode('utf-16-le')
            if len(raw) > 2560:
                raise OSError('Credential too large')
            buf = c.create_string_buffer(raw)
            record = Credential(kind=1, target=service, user=user, size=len(raw),
                                blob=c.addressof(buf), persist=2)
            if not api.CredWriteW(c.byref(record), 0):
                raise c.WinError(c.get_last_error())
            return
        if not api.CredReadW(service, 1, 0, c.byref(entry)):
            if c.get_last_error() == 1168:
                return None
            raise c.WinError(c.get_last_error())
        try:
            if entry.contents.user != user:
                raise OSError('Unexpected account')
            if action == 'get':
                return c.string_at(entry.contents.blob, entry.contents.size).decode('utf-16-le')
            if not api.CredDeleteW(service, 1, 0):
                raise c.WinError(c.get_last_error())
        finally:
            api.CredFree(entry)


class Linux:
    def operate(self, service, user, action, value=None):
        op = {'get':['lookup'], 'set':['store','--label=Baidu Pan Helper'], 'delete':['clear']}
        result = subprocess.run(['/usr/bin/secret-tool', *op[action], 'service', service, 'username', user],
                                input=(value or '').encode(), capture_output=True, timeout=60)
        if action == 'get' and result.returncode == 1 and not result.stderr:
            return None
        if result.returncode:
            raise OSError('Secret Service unavailable')
        if action == 'get':
            return result.stdout.decode().rstrip('\n')


class Store:
    def __init__(self):
        if sys.platform == 'darwin':
            self.backend = Mac()
        elif sys.platform == 'win32':
            self.backend = Windows()
        elif sys.platform.startswith('linux') and shutil.which('/usr/bin/secret-tool'):
            self.backend = Linux()
        else:
            raise OSError('No native credential backend')

    def get_password(self, service, user):
        return self.backend.operate(service, user, 'get')

    def set_password(self, service, user, value):
        self.backend.operate(service, user, 'set', value)

    def delete_password(self, service, user):
        self.backend.operate(service, user, 'delete')
