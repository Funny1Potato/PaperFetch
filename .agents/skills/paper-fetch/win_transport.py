"""One anonymous WinHTTP GET, with no implicit redirects or authentication.

Used only after an interrupted Python TLS handshake on selected public routes.
The caller (net) owns URL policy, redirects, per-source pacing and size limits.
"""
from contextlib import ExitStack, contextmanager
import ctypes as c
from functools import lru_cache
import ssl
import sys


@lru_cache(maxsize=1)
def _api():
    # LOAD_LIBRARY_SEARCH_SYSTEM32; never load a DLL from the downloads directory.
    dll = c.WinDLL("winhttp.dll", use_last_error=True, winmode=0x800)
    ptr, text, dword = c.c_void_p, c.c_wchar_p, c.c_uint32

    def bind(name, result, *args):
        fn = getattr(dll, "WinHttp" + name)
        fn.argtypes, fn.restype = args, result

    bind("Open", ptr, text, dword, text, text, dword)
    bind("Connect", ptr, ptr, text, c.c_ushort, dword)
    bind("OpenRequest", ptr, ptr, text, text, text, text, ptr, dword)
    bind("SetTimeouts", c.c_int, ptr, c.c_int, c.c_int, c.c_int, c.c_int)
    bind("SetOption", c.c_int, ptr, dword, ptr, dword)
    bind("SendRequest", c.c_int, ptr, text, dword, ptr, dword, dword, c.c_size_t)
    bind("ReceiveResponse", c.c_int, ptr, ptr)
    bind("QueryHeaders", c.c_int, ptr, dword, text, ptr, ptr, ptr)
    bind("ReadData", c.c_int, ptr, ptr, dword, ptr)
    bind("CloseHandle", c.c_int, ptr)
    return dll


def _check(ok):
    if ok:
        return ok
    code = c.get_last_error()
    if code == 12002:  # ERROR_WINHTTP_TIMEOUT
        raise TimeoutError
    if code in (12037, 12038, 12045, 12057, 12157, 12169, 12170, 12175, 12179):
        raise ssl.SSLError("WinHTTP TLS failure")
    raise OSError(code, "WinHTTP request failed")


class _Response:
    def __init__(self, api, request):
        self.api, self.request = api, request
        self.status = int(self.getheader(None))

    def getheader(self, name):
        # WINHTTP_QUERY_STATUS_CODE or WINHTTP_QUERY_CUSTOM. Never dump raw headers.
        query = 19 if name is None else 65535
        text = c.create_unicode_buffer(16384)
        size = c.c_uint32(c.sizeof(text))
        ok = self.api.WinHttpQueryHeaders(self.request, query, name, text, c.byref(size), None)
        if not ok and name is not None and c.get_last_error() == 12150:  # HEADER_NOT_FOUND
            return None
        _check(ok)
        return text.value

    @property
    def length(self):
        value = self.getheader("Content-Length")
        if value is None:
            return None
        if not value.isascii() or not value.isdecimal() or len(value) > 20:
            raise OSError("Invalid Content-Length")
        return int(value)

    def read(self, limit):
        buf = c.create_string_buffer(65536)
        count = c.c_uint32()
        body = bytearray()
        while len(body) < limit:
            size = min(len(buf), limit - len(body))
            _check(self.api.WinHttpReadData(self.request, buf, size, c.byref(count)))
            if not count.value:
                break
            body.extend(buf[:count.value])
        return bytes(body)


@contextmanager
def response(host, path, agent, accept, timeout):
    api = _api()
    with ExitStack() as stack:
        def handle(value):
            _check(value)
            stack.callback(api.WinHttpCloseHandle, value)
            return value

        def option(target, key, flags):
            val = c.c_uint32(flags)
            _check(api.WinHttpSetOption(target, key, c.byref(val), c.sizeof(val)))

        session = handle(api.WinHttpOpen(agent, 1, None, None, 0))  # NO_PROXY, same as http.client
        _check(api.WinHttpSetTimeouts(session, 8000, 10000, 10000, timeout * 1000))
        # SECURE_PROTOCOLS: TLS 1.2 plus TLS 1.3 on Server 2022 / Windows 11 and up.
        option(session, 84, 0x800 | (0x2000 if sys.getwindowsversion().build >= 20348 else 0))
        connection = handle(api.WinHttpConnect(session, host, 443, 0))
        # SECURE | ESCAPE_DISABLE: the path and query are already percent-encoded.
        request = handle(api.WinHttpOpenRequest(connection, "GET", path, None, None, None, 0x800000 | 0x40))
        option(request, 63, 1 | 2 | 4)  # Disable cookies, redirects, automatic authentication.
        headers = f"Accept: {accept}\r\nAccept-Encoding: identity\r\n"
        _check(api.WinHttpSendRequest(request, headers, len(headers), None, 0, 0, 0))
        _check(api.WinHttpReceiveResponse(request, None))
        yield _Response(api, request)
