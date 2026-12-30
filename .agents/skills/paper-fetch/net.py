"""Bounded HTTPS GETs. Authentication is attached to exactly one origin, never replayed on redirects."""
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from functools import partial
import http.client
import json
import math
import os
import re
import ssl
import sys
import tempfile
import time
from urllib.parse import urljoin, urlsplit

import vault

VERSION = "0.4.0"
# Keep local receipts readable while blocking every online route, including
# aggregator links and redirects. Do not expose an end-user bypass.
PAUSED = {"biorxiv": "biorxiv.org", "medrxiv": "medrxiv.org", "figshare": "figshare.com"}
MAX_FILE = 96 * 1024 * 1024
DEFAULT_COOLDOWN = 60
MAX_COOLDOWN = 24 * 60 * 60
API_HOSTS = {"api.elsevier.com", "api.wiley.com", "onlinelibrary.wiley.com", "api.unpaywall.org", "api.openalex.org",
             "api.core.ac.uk", "api.semanticscholar.org",
             "eutils.ncbi.nlm.nih.gov", "api.biorxiv.org", "api.figshare.com",
             "content.openalex.org", "www.ebi.ac.uk", "pmc-oa-opendata.s3.amazonaws.com", "api.crossref.org"}
# Public file hosts remain eligible for aggregator PDF links, unlike API_HOSTS.
PUBLIC_FILES = {"zenodo.org", "ndownloader.figshare.com", "www.biorxiv.org", "www.medrxiv.org", "arxiv.org"}
PUBLISHERS = {"www.frontiersin.org": ("frontiersin.org",), "www.mdpi.com": ("mdpi-res.com",),
              "harvest.aps.org": (), "cdn.elifesciences.org": ()}
API_HOSTS.update(PUBLISHERS)
# Aggregator links are data, NOT arbitrary fetch instructions. Restrict to known archives.
ARCHIVES = ("arxiv.org", "zenodo.org", "osf.io", "hal.science", "europepmc.org",
            "pdfs.semanticscholar.org", "aclanthology.org", "proceedings.mlr.press", "openaccess.thecvf.com",
            "ebi.ac.uk", "biorxiv.org", "medrxiv.org", "figshare.com", "doaj.org",
            "repository.cam.ac.uk", "eprints.whiterose.ac.uk", "ora.ox.ac.uk",
            "escholarship.org", "dspace.mit.edu", "pure.mpg.de", "core.ac.uk")
CDN = ("amazonaws.com", "cloudfront.net", "r2.cloudflarestorage.com", "r2.dev", "silverchair-cdn.com")
REDIRECTS = {**PUBLISHERS, "api.wiley.com": ("wiley.com", "wiley-vch.de") + CDN,
             "onlinelibrary.wiley.com": ("wiley.com", "wiley-vch.de"),
             "api.elsevier.com": ("elsevier.com", "sciencedirect.com", "sciencedirectassets.com") + CDN,
             "content.openalex.org": ("openalex.org",) + CDN,
             "api.core.ac.uk": ("core.ac.uk",),
             "api.biorxiv.org": (), "www.biorxiv.org": (), "www.medrxiv.org": (),
             "zenodo.org": (), "api.figshare.com": (), "ndownloader.figshare.com": (),
             "journals.plos.org": ("plos.org",) + CDN}


class Failure(Exception):
    def __init__(self, code, hint, *, diagnostic=None):
        self.code, self.hint = code, hint
        self.diagnostic = diagnostic
        super().__init__(hint)


class CoreFileChallenge(Failure):
    """Do not retry a challenged CORE mirror via the metered redirect."""


def _in(host, suffixes):
    return any(host == domain or host.endswith("." + domain) for domain in suffixes)


def require_online(source):
    if source in PAUSED:
        action = ("已有清单可用 --list-supplements 或 --import-supplement。" if source == "figshare"
                  else "本地 JATS 可用 import-preprint 离线导入。")
        raise Failure("source_disabled", f"{source} 在线渠道已暂停。{action}")


def core_mirror(host):
    return host != "api.core.ac.uk" and _in(host, ("core.ac.uk",))


def _target(url):
    try:
        p = urlsplit(url)
        if (p.scheme == "https" and p.hostname and p.port in (None, 443) and p.username is None
                and url.isascii() and all(32 < ord(c) < 127 and c != "\\" for c in url)):
            for source, domain in PAUSED.items():
                if _in(p.hostname.rstrip("."), (domain,)):
                    require_online(source)
            return p.hostname, (p.path or "/") + ("?" + p.query if p.query else "")
    except (ValueError, TypeError):
        pass
    raise Failure("unsafe_url", "仅允许受支持的 HTTPS 站点。")


def archive_link(url):
    try:
        if not isinstance(url, str):
            return False
        host, path = _target(url)
        # Allow only the public file endpoint, not the entire university domain.
        if host == "pure.rug.nl":
            return bool(re.fullmatch(r"/ws/files/[1-9][0-9]*/[A-Za-z0-9_-][A-Za-z0-9._-]*[.]pdf", path, re.I))
        return _in(host, ARCHIVES)
    except Failure:
        return False


def _cooldown_until(path, now):
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return 0
        with path.open("rb") as stream:
            data = stream.read(33)
        if len(data) <= 32:
            until = float(data)
            if now < until <= now + MAX_COOLDOWN:
                return until
    except (OSError, ValueError):
        pass
    return 0


def _save_cooldown(path, until):
    # Only a 429 creates a sidecar. Never replace the locked legacy pace file,
    # and never turn an HTTP 429 into a generic network failure on a disk error.
    try:
        if path.is_symlink() or path.parent.is_symlink() or _cooldown_until(path, time.time()) >= until:
            return
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            stage = os.path.join(tmp, "deadline")
            with open(stage, "xb") as stream:
                stream.write(str(until).encode("ascii"))
            os.replace(stage, path)
    except OSError:
        pass


def _check_cooldown(host, path):
    now = time.time()
    remaining = _cooldown_until(path, now) - now
    if remaining > 0:
        raise _http_error(host, 429, retry_after=math.ceil(remaining))


def _pace(host):
    # Share one timestamp per origin across GUI and agent processes.
    import msvcrt
    seconds = {"api.wiley.com": 10.2, "onlinelibrary.wiley.com": 10.2,
               "api.core.ac.uk": 6.1, "api.semanticscholar.org": 1.1,
               "eutils.ncbi.nlm.nih.gov": 0.4, "api.biorxiv.org": 1.1,
               "www.biorxiv.org": 1.1, "www.medrxiv.org": 1.1,
               "zenodo.org": 2.1, "api.figshare.com": 1.1, "ndownloader.figshare.com": 1.1,
               "api.elsevier.com": 1.0, "api.crossref.org": 1.1,
               "arxiv.org": 3.1, "www.ebi.ac.uk": 0.4}.get(host, 1.1 if host in PUBLISHERS else 0.25)
    folder = vault.user_dir() / "pace"
    folder.mkdir(parents=True, exist_ok=True)
    # Never derive local path components from arbitrary repository subdomains.
    name = host if host in API_HOSTS or host in PUBLIC_FILES else "archive"
    cooldown = folder / (name + ".429") if name != "archive" else None
    with (folder / name).open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Failure("busy", "该来源正在被另一个任务使用，请稍后再试。") from None
        try:
            if cooldown is not None:
                _check_cooldown(host, cooldown)
            f.seek(0)
            last = float(f.read(64) or 0)
            wait = last + seconds - time.time()
            if wait > 0:
                time.sleep(min(wait, seconds))
                # An earlier in-flight request may have hit 429 during ordinary pacing.
                if cooldown is not None:
                    _check_cooldown(host, cooldown)
            f.truncate(0)
            f.write(str(time.time()).encode("ascii"))
            f.flush()
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    if cooldown is not None:
        return partial(_save_cooldown, cooldown)


def _retry_seconds(value, now):
    if isinstance(value, str) and 0 < len(value) <= 64:
        value = value.strip(" \t")
        if re.fullmatch(r"[0-9]+", value):
            return int(value)
        if value.endswith(" GMT"):
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is not None and (delay := when.timestamp() - now) > 0:
                    return delay
            except (TypeError, ValueError, OverflowError, OSError):
                pass
    return 0


def _retry_hint(value):
    # Do not copy arbitrary server text into a receipt. This is advice, not a retry loop.
    delay = value if isinstance(value, int) else math.ceil(_retry_seconds(value, time.time()))
    if delay > 99_999_999:
        return "等待时间超出本地冷却上限，请按服务端要求等待后再试。"
    hint = f"请至少等待 {delay} 秒再试。" if delay else "请稍后再试。"
    if delay > MAX_COOLDOWN:
        hint += f"本地冷却最多记录 {MAX_COOLDOWN} 秒，结束后仍请按服务端要求等待。"
    return hint


def _throttled(origin, response, record_cooldown):
    now = time.time()
    try:
        delay = _retry_seconds(response.getheader("Retry-After"), now)
    except (OSError, http.client.HTTPException):
        # WinHTTP may fail to read an oversized header. The status is still 429.
        delay = 0
    if record_cooldown is not None:
        delay = delay or DEFAULT_COOLDOWN
        record_cooldown(now + min(delay, MAX_COOLDOWN))
    return _http_error(origin, 429, retry_after=math.ceil(delay))


def _http_error(host, status, *, origin=None, challenge=False, retry_after=None):
    hint = {400: "请求参数或密钥格式不正确。", 401: "请核对密钥和 API 授权。",
            403: "访问被拒，请核对授权、机构网络和格式权限。",
            404: "该来源未返回资源，不能据此判定文献不存在。",
            406: "该格式不可用。"}.get(status, "来源未正常响应。")
    if host == "api.wiley.com":
        hint = {400: "Wiley 未收到有效的 TDM Token，请检查凭据和 DOI。",
                403: "请核对 Wiley TDM Token 是否有效。",
                404: "请核对 Wiley DOI、校园网及学校订阅范围。"}.get(status, hint)
    if host == "api.elsevier.com" and status in (401, 403):
        hint = "请核对 Elsevier Key、ScienceDirect API 权限、校园网及所需格式授权。"
    stage = {"api.biorxiv.org": "bioRxiv/medRxiv 版本接口", "www.biorxiv.org": "bioRxiv 全文站",
             "www.medrxiv.org": "medRxiv 全文站", "api.figshare.com": "Figshare 记录接口",
             "ndownloader.figshare.com": "Figshare 文件服务"}.get(origin or host)
    if status == 429:
        hint = (stage or "该来源") + "已限流，本批已暂停。" + _retry_hint(retry_after)
    if stage and status == 403:
        if challenge:
            hint = stage + "要求浏览器验证，已停止自动请求。请在官方网页手动核对访问权限。"
        elif (origin or host) == "api.figshare.com":
            hint = stage + "拒绝了清单查询，不能据此判断没有附件。请在 Figshare 官网核对记录和公开状态。"
        else:
            hint = stage + "拒绝访问，未取得文件或记录。请在官方网页核对开放状态和访问权限。"
    return Failure(f"http_{status}", hint)


def _redirect(origin, initial, host, path, supplement):
    # Only follow a repository file to its own storage object. Signed queries
    # are short lived; they never enter a receipt or a diagnostic.
    if origin == "pure.rug.nl":
        return False
    if origin == "www.ebi.ac.uk":
        match = re.fullmatch(r"/biostudies/files/([SE]-[A-Z0-9-]+)/(.+)", initial)
        if not supplement or not match or host != "ftp.ebi.ac.uk":
            return False
        record, name = match.groups()
        suffix = record + "/Files/" + name
        # Europe PMC studies use the public archive sharded by the final three digits.
        if re.fullmatch(r"S-EPMC[1-9][0-9]{2,11}", record):
            target = f"/pub/databases/biostudies/S-EPMC/{record[-3:]}/{suffix}"
            if path == target:
                return True
        return bool(re.fullmatch(r"/biostudies/(?:fire|nfs)/[A-Z0-9-]+/[0-9]+/" + re.escape(suffix), path))
    if origin == "ndownloader.figshare.com" and supplement:
        match = re.fullmatch(r"/files/([1-9][0-9]*)", initial)
        key = path.partition("?")[0]
        return bool(match and re.fullmatch(r"[a-f0-9]{32}[.]r2[.]cloudflarestorage[.]com", host)
                    and re.fullmatch(r"/figshare-com-storage/" + match[1] + r"/[^/]+", key)
                    and not re.search(r"/[.]{1,2}$|%2[eEfF]|%5[cC]", key))
    if origin == "zenodo.org" and initial.startswith("/api/records/"):
        # A concept identifier may resolve to a concrete version. Do not let
        # a file change identity or a metadata request turn into a download.
        return bool(not supplement and host == origin and re.fullmatch(r"/api/records/[0-9]+/?", initial)
                    and re.fullmatch(r"/api/records/[0-9]+/?", path))
    targets = REDIRECTS.get(origin, ARCHIVES + CDN if _in(origin, ARCHIVES) else ())
    return host == origin or _in(host, targets)


def _native_route(origin, host, path):
    # Called after the ordinary per-hop checks. Never switch transports for
    # credentialed requests, arbitrary repository links or a new redirect origin.
    if origin == "www.ebi.ac.uk":
        if host == "ftp.ebi.ac.uk":
            return path.startswith(("/biostudies/", "/pub/databases/biostudies/"))  # Checked by _redirect.
        return host == origin and path.startswith(("/europepmc/webservices/rest/",
                                                   "/biostudies/api/v1/", "/biostudies/files/"))
    return bool(origin == host == "aclanthology.org" and re.fullmatch(r"/[A-Za-z0-9._-]+[.]pdf", path))


@contextmanager
def _response(host, path, headers, timeout, allow_native):
    # Only retry an interrupted *connect*, before sending any HTTP bytes.
    # Verification failures, errors reading a response and HTTP statuses never switch stacks.
    conn = http.client.HTTPSConnection(host, timeout=8 if allow_native else timeout)
    try:
        if allow_native:
            try:
                conn.connect()
            except (ssl.SSLEOFError, TimeoutError, ConnectionResetError):
                conn.close()
                import win_transport
                with win_transport.response(host, path, headers["User-Agent"], headers["Accept"], timeout) as r:
                    yield r
                return
            conn.sock.settimeout(timeout)
        conn.request("GET", path, headers=headers)
        yield conn.getresponse()
    finally:
        conn.close()


def get(url, *, headers=None, accept="*/*", limit=MAX_FILE, supplement=False):
    origin, initial_path = _target(url)
    if not isinstance(accept, str) or not accept.isascii() or not accept.isprintable():
        raise Failure("unsafe_headers", "请求格式字段不合法。")
    # Europe PMC assembles the ZIP on demand. Do not let it redirect a
    # supplement-only request to article XML or an unrelated download.
    bundle = supplement and origin == "www.ebi.ac.uk" and initial_path.startswith("/europepmc/")
    fulltext = origin == "www.ebi.ac.uk" and initial_path.endswith("/fullTextXML")
    timeout = 90 if bundle else 60 if fulltext else 22
    object_request = origin == "api.elsevier.com" and initial_path.startswith("/content/object/")
    if origin not in API_HOSTS and origin != "journals.plos.org" and not archive_link(url):
        raise Failure("unsupported_host", "不在受支持的来源内。")
    allowed = {"api.elsevier.com": {"X-ELS-APIKey", "X-ELS-Insttoken"},
               "api.core.ac.uk": {"Authorization"},
               "api.semanticscholar.org": {"x-api-key"},
               "api.wiley.com": {"Wiley-TDM-Client-Token"}}
    if headers and not set(headers) <= allowed.get(origin, set()):
        raise Failure("unsafe_headers", "已阻止向不匹配的站点发送认证信息。")
    try:
        record_cooldown = _pace(origin)
        for hop in range(6):
            host, path = _target(url)
            if hop and not _redirect(origin, initial_path, host, path, supplement):
                raise Failure("blocked_redirect", "跳转超出来源许可列表，已停止。")
            if hop and (origin in PUBLISHERS or origin in ("api.core.ac.uk", "api.semanticscholar.org",
                                                           "zenodo.org", "api.figshare.com", "api.biorxiv.org",
                                                           "eutils.ncbi.nlm.nih.gov", "www.biorxiv.org", "www.medrxiv.org")):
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
            native = sys.platform == "win32" and not headers and _native_route(origin, host, path)
            with _response(host, path, request_headers, timeout, native) as r:
                # A challenge page can also be served as HTML with status 200 or 503.
                # Preserve actual throttling even if a server adds a challenge header.
                challenge = r.status != 429 and r.getheader("cf-mitigated") == "challenge"
                if challenge and r.status != 403:
                    raise Failure("browser_challenge", "来源要求浏览器验证，已停止自动请求。请在官方网页核对访问权限。")
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    url = urljoin(url, r.getheader("Location"))
                    continue
                if r.status != 200:
                    if bundle and 500 <= r.status < 600:
                        raise Failure(f"http_{r.status}", "Europe PMC 资料包接口返回服务端错误，未取得 ZIP，不能据此判断没有附件。")
                    if core_mirror(host) and challenge:
                        raise CoreFileChallenge("http_403", "CORE 文件站要求浏览器验证，已停止请求该镜像；不能据此判断 API 密钥无效。")
                    if r.status == 429:
                        raise _throttled(origin, r, record_cooldown)
                    raise _http_error(host, r.status, origin=origin, challenge=challenge)
                if supplement:
                    mime = (r.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if mime in {"text/html", "text/xml", "application/xml", "application/json"} or mime.endswith(("+xml", "+json")):
                        raise Failure("error_response", "附件端点返回网页或错误消息，未保存。")
                expected = r.length
                if expected is not None and expected > limit:
                    raise Failure("too_large", "响应超出大小上限。")
                data = r.read(limit + 1)
                if len(data) > limit:
                    raise Failure("too_large", "响应超出大小上限。")
                if expected is not None and len(data) != expected:
                    raise Failure("truncated", "下载不完整，未保存。")
                return data
        raise Failure("redirect_limit", "跳转次数过多。")
    except ssl.SSLCertVerificationError:
        raise Failure("tls", "TLS 证书校验失败，已停止。请核对系统时间、网络和证书信任链。") from None
    except ssl.SSLError:
        raise Failure("tls", "TLS 安全连接失败或中断，请核对网络和证书。") from None
    except TimeoutError:
        stage = "Europe PMC 资料包" if bundle else "Europe PMC 正文" if fulltext else "来源"
        raise Failure("timeout", stage + "响应超时。") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise Failure("network", "网络连接或响应异常，请检查网络后重试。") from None


def metadata(url, *, accept="application/json", headers=None):
    try:
        obj = json.loads(get(url, accept=accept, headers=headers, limit=4 * 1024 * 1024))
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        pass
    raise Failure("invalid_json", "来源未返回有效的 JSON 数据。")
