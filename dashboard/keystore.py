"""API keys for the optional paid features, kept in Windows Credential Manager. Keys are never printed, logged, sent to the
page or written to a file. Without a key saved here, nothing in Qwen Live talks to a paid service."""
import os
import re

PREFIX = "QwenLiveDashboard/"
NAMES = {"deepseek": ("DeepSeek API key", r"sk-[\w-]{16,}"), "anthropic": ("Claude API key", r"sk-ant-[\w-]{16,}")}


def _api():
    import ctypes
    import ctypes.wintypes as wt

    class CRED(ctypes.Structure):
        _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR), ("Comment", wt.LPWSTR),
                    ("LastWritten", wt.FILETIME), ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ctypes.c_void_p),
                    ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR)]
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    a.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(CRED))]
    a.CredWriteW.argtypes = [ctypes.POINTER(CRED), wt.DWORD]
    a.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
    a.CredFree.argtypes = [ctypes.c_void_p]
    return a, CRED, ctypes


def get(name):
    if os.name != "nt":
        return ""
    a, CRED, ct = _api()
    p = ct.POINTER(CRED)()
    if not a.CredReadW(PREFIX + name, 1, 0, ct.byref(p)):
        return ""
    try:
        return ct.string_at(p.contents.CredentialBlob, p.contents.CredentialBlobSize).decode("utf-16-le")
    finally:
        a.CredFree(p)


def has(name):
    try:
        return bool(get(name))
    except OSError:
        return False


def problem(name, value):
    """Why this does not look like the right key, or '' if it does. Never includes the value."""
    if name not in NAMES:
        return "Unknown key."
    if not value:
        return "Nothing was entered."
    if re.search(r"\s", value) or len(value) > 400 or not re.fullmatch(NAMES[name][1], value):
        return "That does not look like a %s." % NAMES[name][0]
    return ""


def put(name, value):
    """Returns (ok, message)."""
    if os.name != "nt":
        return False, "Saving keys needs Windows for now."
    value = (value or "").strip()
    bad = problem(name, value)
    if bad:
        return False, bad + " Nothing was saved."
    a, CRED, ct = _api()
    blob = value.encode("utf-16-le")
    buf = ct.create_string_buffer(blob, len(blob))
    c = CRED(Type=1, TargetName=PREFIX + name, CredentialBlobSize=len(blob), CredentialBlob=ct.cast(buf, ct.c_void_p),
             Persist=2, UserName="qwen-live")
    if not a.CredWriteW(ct.byref(c), 0):
        return False, "Windows would not store the key (error %d)." % ct.get_last_error()
    return True, "%s saved in Windows Credential Manager." % NAMES[name][0]


def delete(name):
    if os.name != "nt" or name not in NAMES:
        return False
    return bool(_api()[0].CredDeleteW(PREFIX + name, 1, 0))
