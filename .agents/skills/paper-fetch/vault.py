"""Local, per-user settings. A missing or corrupt vault never triggers a plaintext fallback."""
import ctypes as ct
import json
import os
import re
import tempfile
from pathlib import Path

FIELDS = ("elsevier", "insttoken", "wiley", "unpaywall", "openalex", "core", "semanticscholar")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] if HERE.parent.name == "skills" and HERE.parent.parent.name in (".agents", ".dsh") else HERE
DEFAULT_OUTPUT = ROOT / "文献下载"


class SettingsError(Exception):
    pass


def user_dir():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise SettingsError("需要 Windows 本地用户环境及 LOCALAPPDATA。")
    return Path(os.environ["LOCALAPPDATA"]) / "PaperFetch"


class Blob(ct.Structure):
    _fields_ = [("length", ct.c_uint32), ("ptr", ct.c_void_p)]


def _protect(data, decrypt=False):
    crypt = ct.WinDLL("crypt32", use_last_error=True)
    free = ct.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes, free.restype = [ct.c_void_p], ct.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ct.POINTER(Blob), ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_uint32, ct.POINTER(Blob)]
    fn.restype = ct.c_int
    buffer = ct.create_string_buffer(data)
    src, dst = Blob(len(data), ct.addressof(buffer)), Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN, current user only (not LOCAL_MACHINE).
        if not fn(ct.byref(src), None, None, None, None, 1, ct.byref(dst)):
            raise SettingsError("Windows 加解密失败，请使用保存密钥的 Windows 账户。")
        return ct.string_at(dst.ptr, dst.length)
    finally:
        ct.memset(ct.addressof(buffer), 0, len(data))
        if dst.ptr:
            ct.memset(dst.ptr, 0, dst.length)
            free(dst.ptr)


def validate(values):
    if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
        raise SettingsError("配置文件格式错误。")
    clean = {k: values.get(k, "").strip() for k in FIELDS}
    for key, value in clean.items():
        if value and not re.fullmatch(r"[!-~]{1,4096}", value):
            raise SettingsError(f"{key} 只接受单行英文字符，请检查是否有空格或换行。")
    if clean["unpaywall"] and not re.fullmatch(r"[^@]+@[^@.]+(?:\.[^@.]+)+", clean["unpaywall"]):
        raise SettingsError("请填写有效的 Unpaywall 联系邮箱。")
    if clean["insttoken"] and not clean["elsevier"]:
        raise SettingsError("Insttoken 需要与 Elsevier API Key 一起填写。")
    dest = Path(values.get("output") or DEFAULT_OUTPUT)
    if not dest.is_absolute() or dest.drive.startswith("\\") or any(p in {"..", "."} for p in dest.parts):
        raise SettingsError("请选择本机绝对路径作为下载目录。")
    clean["output"] = str(dest)
    return clean


def load():
    path = user_dir() / "settings.dpapi"
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return validate({})
    except OSError:
        raise SettingsError("无法读取本机设置。") from None
    try:
        return validate(json.loads(_protect(data, decrypt=True)))
    except (ValueError, OSError):
        raise SettingsError("本机设置损坏或无法解密，未覆盖原文件。") from None


def save(values):
    clean = validate(values)
    folder = user_dir()
    ciphertext = _protect(json.dumps(clean, ensure_ascii=False).encode("utf-8"))
    folder.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(ciphertext)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, folder / "settings.dpapi")
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
    return clean


def status(values):
    return {"configured": {key: bool(values.get(key)) for key in FIELDS},
            "output": values["output"], "vault": "Windows DPAPI / current user"}
