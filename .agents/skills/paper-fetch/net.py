"""Bounded HTTPS GETs. Authentication is attached to exactly one origin, never replayed on redirects."""
import http.client
import json
import ssl
import time
from urllib.parse import urljoin, urlsplit

import vault

VERSION = "0.3.0"
MAX_FILE = 96 * 1024 * 1024
API_HOSTS = {"api.elsevier.com", "api.wiley.com", "onlinelibrary.wiley.com", "api.unpaywall.org", "api.openalex.org",
             "content.openalex.org", "www.ebi.ac.uk", "pmc-oa-opendata.s3.amazonaws.com", "api.crossref.org"}
PUBLISHERS = {"www.frontiersin.org": ("frontiersin.org",), "www.mdpi.com": ("mdpi-res.com",),
              "harvest.aps.org": (), "cdn.elifesciences.org": ()}
API_HOSTS.update(PUBLISHERS)
# Unpaywall links are data, NOT arbitrary fetch instructions. Restrict to known archives.
ARCHIVES = ("arxiv.org", "zenodo.org", "osf.io", "hal.science", "europepmc.org",
            "ebi.ac.uk", "biorxiv.org", "medrxiv.org", "figshare.com", "doaj.org",
            "repository.cam.ac.uk", "eprints.whiterose.ac.uk", "ora.ox.ac.uk",
            "escholarship.org", "dspace.mit.edu", "pure.mpg.de", "core.ac.uk")
CDN = ("amazonaws.com", "cloudfront.net", "r2.cloudflarestorage.com", "r2.dev", "silverchair-cdn.com")
REDIRECTS = {**PUBLISHERS, "api.wiley.com": ("wiley.com", "wiley-vch.de") + CDN,
             "onlinelibrary.wiley.com": ("wiley.com", "wiley-vch.de"),
             "api.elsevier.com": ("elsevier.com", "sciencedirect.com", "sciencedirectassets.com") + CDN,
             "content.openalex.org": ("openalex.org",) + CDN,
             "journals.plos.org": ("plos.org",) + CDN}


class Failure(Exception):
    def __init__(self, code, hint):
        self.code, self.hint = code, hint
        super().__init__(hint)


def _in(host, suffixes):
    return any(host == domain or host.endswith("." + domain) for domain in suffixes)


def _target(url):
    try:
        p = urlsplit(url)
        if (p.scheme == "https" and p.hostname and p.port in (None, 443) and p.username is None
                and url.isascii() and all(32 < ord(c) < 127 and c != "\\" for c in url)):
            return p.hostname, (p.path or "/") + ("?" + p.query if p.query else "")
    except (ValueError, TypeError):
        pass
    raise Failure("unsafe_url", "仅允许受支持的 HTTPS 站点。")


def archive_link(url):
    try:
        return isinstance(url, str) and _in(_target(url)[0], ARCHIVES)
    except Failure:
        return False


def _pace(host):
    # Share one timestamp per origin across GUI and agent processes.
    import msvcrt
    seconds = {"api.wiley.com": 10.2, "onlinelibrary.wiley.com": 10.2,
               "api.elsevier.com": 1.0, "api.crossref.org": 1.1,
               "arxiv.org": 3.1, "www.ebi.ac.uk": 0.4}.get(host, 1.1 if host in PUBLISHERS else 0.25)
    folder = vault.user_dir() / "pace"
    folder.mkdir(parents=True, exist_ok=True)
    # Never derive local path components from arbitrary repository subdomains.
    name = host if host in API_HOSTS or host == "arxiv.org" else "archive"
    with (folder / name).open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Failure("busy", "该来源正在被另一个任务使用，请稍后再试。") from None
        try:
            f.seek(0)
            last = float(f.read(64) or 0)
            wait = last + seconds - time.time()
            if wait > 0:
                time.sleep(min(wait, seconds))
            f.truncate(0)
            f.write(str(time.time()).encode("ascii"))
            f.flush()
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _http_error(host, status):
    hint = {400: "请求参数或密钥格式不正确。", 401: "请核对密钥和 API 授权。",
            403: "访问被拒，请核对授权、机构网络和格式权限。",
            404: "该来源未返回资源，不能据此判定文献不存在。",
            406: "该格式不可用。", 429: "已限流，请稍后重试。"}.get(status, "来源未正常响应。")
    if host == "api.wiley.com":
        hint = {400: "Wiley 未收到有效的 TDM Token，请检查凭据和 DOI。",
                403: "请核对 Wiley TDM Token 是否有效。",
                404: "请核对 Wiley DOI、校园网及学校订阅范围。"}.get(status, hint)
    if host == "api.elsevier.com" and status in (401, 403):
        hint = "请核对 Elsevier Key、ScienceDirect API 权限、校园网及所需格式授权。"
    return Failure(f"http_{status}", hint)


def get(url, *, headers=None, accept="*/*", limit=MAX_FILE, supplement=False):
    origin, initial_path = _target(url)
    object_request = origin == "api.elsevier.com" and initial_path.startswith("/content/object/")
    if origin not in API_HOSTS and origin != "journals.plos.org" and not archive_link(url):
        raise Failure("unsupported_host", "不在受支持的来源内。")
    allowed = {"api.elsevier.com": {"X-ELS-APIKey", "X-ELS-Insttoken"},
               "api.wiley.com": {"Wiley-TDM-Client-Token"}}
    if headers and not set(headers) <= allowed.get(origin, set()):
        raise Failure("unsafe_headers", "已阻止向不匹配的站点发送认证信息。")
    targets = REDIRECTS.get(origin, ARCHIVES + CDN if archive_link(url) else ())
    try:
        _pace(origin)
        for hop in range(6):
            host, path = _target(url)
            if hop and host != origin and not _in(host, targets):
                raise Failure("blocked_redirect", "跳转超出来源许可列表，已停止。")
            if hop and origin in PUBLISHERS:
                _pace(origin)
            if hop and (supplement or object_request) and (
                    (host == "api.elsevier.com" and not path.startswith("/content/object/"))
                    or host in ("api.wiley.com", "pmc-oa-opendata.s3.amazonaws.com")
                    or "/doi/pdf/" in path or "/doi/epdf/" in path):
                raise Failure("blocked_redirect", "附件请求跳转至非附件路径，已停止。")
            request_headers = {"User-Agent": f"PaperFetch/{VERSION} (research full-text client)",
                               "Accept": accept, "Accept-Encoding": "identity"}
            if not hop and headers:
                request_headers.update(headers)
            conn = http.client.HTTPSConnection(host, timeout=22)
            try:
                conn.request("GET", path, headers=request_headers)
                r = conn.getresponse()
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    url = urljoin(url, r.getheader("Location"))
                    continue
                if r.status != 200:
                    raise _http_error(host, r.status)
                if supplement:
                    mime = (r.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if mime in {"text/html", "text/xml", "application/xml", "application/json"} or mime.endswith(("+xml", "+json")):
                        raise Failure("error_response", "附件端点返回网页或错误消息，未保存。")
                if r.length is not None and r.length > limit:
                    raise Failure("too_large", "响应超出大小上限。")
                expected = r.length
                data = r.read(limit + 1)
                if len(data) > limit:
                    raise Failure("too_large", "响应超出大小上限。")
                if expected is not None and len(data) != expected:
                    raise Failure("truncated", "下载不完整，未保存。")
                return data
            finally:
                conn.close()
        raise Failure("redirect_limit", "跳转次数过多。")
    except ssl.SSLError:
        raise Failure("tls", "TLS 校验失败，请检查机构网络和证书。") from None
    except TimeoutError:
        raise Failure("timeout", "来源响应超时。") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise Failure("network", "网络连接或响应异常，请检查网络后重试。") from None


def metadata(url, *, accept="application/json"):
    try:
        obj = json.loads(get(url, accept=accept, limit=4 * 1024 * 1024))
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        pass
    raise Failure("invalid_json", "来源未返回有效的 JSON 数据。")
