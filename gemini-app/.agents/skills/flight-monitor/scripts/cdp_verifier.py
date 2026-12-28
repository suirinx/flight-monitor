"""Zero-dependency local Chrome DevTools Protocol (CDP) browser verifier for Flight Monitor.

Strictly pure Python stdlib (no Playwright/Selenium/websockets packages required):
- Connects ONLY to loopback Chrome CDP endpoints (127.0.0.1 / localhost / ::1).
- Optionally launches an isolated Chrome instance (--user-data-dir) so daily tabs/profiles are untouched.
- Creates & closes ONLY its own dedicated target tab (strict tab isolation).
- Auto-retries Google Flights with the currency-free fallback URL when "&curr=CNY" triggers "Oops".
- Strictly halts on CAPTCHA / whaleguard / Akamai / login walls (NEVER bypasses, NEVER fabricates).
- Enforces slow-paced delays and Trip.com L1/L2 vs L3 session decoupling (>24 queries guard).
- Captures verified non-empty full-page PNG screenshots and emits merge-quotes-compatible extra.json.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

_OOPS_PATTERNS = (
    "oops, something went wrong",
    "something went wrong. reload",
    "something went wrong",
    "出现错误",
    "出了点问题",
)

_CAPTCHA_NEG_RE = re.compile(
    r"\b(?:no|not|without|non)(?:\s+(?:a|an|the))?[\s_-]*(?:re|h)?(?:captcha|waf|anti[\s_-]*bot|bot[\s_-]*check|human[\s_-]*verification|challenge|turnstile|datadome|perimeterx)\b"
    r"|\"?captcha_required\"?\s*[:=]\s*\"?(?:false|0|no|none|null)\b"
    r"|无验证码|非验证码|不含验证码|不是验证码|非人机验证|无人机验证",
    re.IGNORECASE,
)

_CLOUDFLARE_CHALLENGE_RE = re.compile(
    r"cloudflare[^,;\n]{0,40}(?:challenge|turnstile|ray|block|bot|human|verify|waf|captcha)"
    r"|(?:challenge|turnstile|block|waf|captcha)[^,;\n]{0,40}cloudflare"
    r"|cf-turnstile|cf_chl|challenges\.cloudflare\.com|/cdn-cgi/challenge-platform",
    re.IGNORECASE,
)

_CAPTCHA_PATTERNS = (
    "verify you are human",
    "verify that you are human",
    "verify that you're human",
    "please verify that you are human",
    "please verify that you're human",
    "are you a robot",
    "i am not a robot",
    "complete the captcha",
    "solve the captcha",
    "unusual traffic from your computer",
    "our systems have detected unusual traffic",
    "whaleguard",
    "slide to verify",
    "please complete the security check",
    "press and hold",
    "bot verification",
    "human verification",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "cf-turnstile",
    "perimeterx",
    "px-captcha",
    "datadome",
    "captcha-delivery",
    "reference #18.",
    "请完成安全验证",
    "人机验证",
    "滑块验证",
    "滑动验证",
    "点选验证",
    "安全验证",
    "验证您是真人",
)

_LOGIN_WALL_PATTERNS = (
    "sign in to continue",
    "sign in required",
    "login required",
    "login_wall",
    "login wall",
    "please log in",
    "member login",
    "请先登录",
    "登录后查看",
)

_CHROME_CANDIDATES_WIN = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
_CHROME_CANDIDATES_MAC = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]
_CHROME_CANDIDATES_LINUX = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
]


def _validate_loopback_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme not in ("http", "ws") or host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"CDP endpoint must be local loopback (http/ws on 127.0.0.1/localhost/::1); got {url!r}"
        )
    return parsed


def _encode_ws_frame(payload: bytes, opcode: int = 0x1, mask_key: bytes | None = None) -> bytes:
    """Encode a masked RFC 6455 client-to-server WebSocket frame."""
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mk = mask_key if (mask_key is not None and len(mask_key) == 4) else os.urandom(4)
    header.extend(mk)
    masked = bytes(b ^ mk[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF on CDP WebSocket")
        buf.extend(chunk)
    return bytes(buf)


def _decode_ws_frame(sock: socket.socket) -> tuple[bool, int, bytes]:
    """Read one RFC 6455 frame from socket -> (fin, opcode, payload)."""
    b1, b2 = _recv_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    mask_key = _recv_exact(sock, 4) if masked else b""
    data = _recv_exact(sock, length) if length else b""
    if masked:
        data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
    return fin, opcode, data


class CDPWebSocket:
    """Minimal pure-stdlib RFC 6455 WebSocket client for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        parsed = _validate_loopback_url(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Expected ws:// URL, got {ws_url!r}")
        self.ws_url = ws_url
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.path = parsed.path or "/"
        if parsed.query:
            self.path = f"{self.path}?{parsed.query}"
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._next_id = 1

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = f"[{self.host}]" if (":" in self.host and not self.host.startswith("[")) else self.host
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {host_hdr}:{self.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        resp = bytearray()
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise ConnectionError("CDP WebSocket handshake closed unexpectedly")
            resp.extend(chunk)
            if len(resp) > 65536:
                sock.close()
                raise ConnectionError("CDP WebSocket handshake header too large")
        header_text = bytes(resp.split(b"\r\n\r\n", 1)[0]).decode("latin-1", errors="replace")
        if "101" not in header_text.splitlines()[0]:
            sock.close()
            raise ConnectionError(f"CDP WebSocket handshake failed: {header_text.splitlines()[0]}")
        expected_accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        accept_hdr = ""
        for ln in header_text.splitlines()[1:]:
            if ln.lower().startswith("sec-websocket-accept:"):
                accept_hdr = ln.split(":", 1)[1].strip()
                break
        if accept_hdr != expected_accept:
            sock.close()
            raise ConnectionError("CDP WebSocket Sec-WebSocket-Accept mismatch")
        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(_encode_ws_frame(b"", opcode=0x8))
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def __enter__(self) -> CDPWebSocket:
        self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _recv_message(self, timeout: float) -> str:
        assert self._sock is not None
        self._sock.settimeout(timeout)
        fragments: list[bytes] = []
        while True:
            fin, opcode, payload = _decode_ws_frame(self._sock)
            if opcode == 0x9:  # Ping -> Pong
                self._sock.sendall(_encode_ws_frame(payload, opcode=0xA))
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x8:  # Close
                raise ConnectionError("CDP WebSocket closed by Chrome")
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        if self._sock is None:
            raise RuntimeError("CDPWebSocket is not connected")
        req_id = self._next_id
        self._next_id += 1
        msg = json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        self._sock.sendall(_encode_ws_frame(msg, opcode=0x1))
        deadline = time.monotonic() + float(timeout if timeout is not None else self.timeout)
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"CDP call {method} timed out after {timeout or self.timeout}s")
            raw = self._recv_message(rem)
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("id") == req_id:
                if "error" in obj:
                    raise RuntimeError(f"CDP error in {method}: {obj['error']}")
                return dict(obj.get("result") or {})


def _cdp_http_json(url: str, *, method: str = "GET", timeout: float = 5.0) -> Any:
    _validate_loopback_url(url)
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def find_chrome_executable() -> str | None:
    """Locate a local Chromium/Chrome/Edge binary without external dependencies."""
    env_p = str(os.environ.get("CHROME_PATH") or "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    if sys.platform.startswith("win"):
        local_app = os.environ.get("LOCALAPPDATA") or ""
        cands = list(_CHROME_CANDIDATES_WIN)
        if local_app:
            cands.insert(0, str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        for c in cands:
            if Path(c).is_file():
                return c
    elif sys.platform == "darwin":
        for c in _CHROME_CANDIDATES_MAC:
            if Path(c).is_file():
                return c
    for name in _CHROME_CANDIDATES_LINUX:
        found = shutil.which(name)
        if found:
            return found
    return None


def probe_cdp(
    cdp_url: str = "http://127.0.0.1:9222",
    *,
    timeout: float = 3.0,
    fallback_ipv6: bool = True,
) -> dict[str, Any]:
    """Probe a local Chrome CDP endpoint (read-only), with automatic loopback IPv6 [::1] fallback."""
    base = cdp_url.rstrip("/")
    _validate_loopback_url(base)
    parsed = urllib.parse.urlparse(base)
    port = parsed.port or 9222
    scheme = parsed.scheme or "http"
    candidates: list[str] = [base]
    if fallback_ipv6 and (parsed.hostname or "").lower() in ("127.0.0.1", "localhost"):
        ipv6_base = f"{scheme}://[::1]:{port}"
        if ipv6_base not in candidates:
            candidates.append(ipv6_base)

    last_exc: Exception | None = None
    for idx, cand in enumerate(candidates):
        try:
            _validate_loopback_url(cand)
            ver = _cdp_http_json(f"{cand}/json/version", timeout=timeout)
            pages = _cdp_http_json(f"{cand}/json/list", timeout=timeout)
            page_cnt = len(pages) if isinstance(pages, list) else 0
            out: dict[str, Any] = {
                "ok": True,
                "cdp_url": cand,
                "browser": ver.get("Browser") or "",
                "protocol_version": ver.get("Protocol-Version") or "",
                "open_pages": page_cnt,
            }
            if idx > 0:
                out["fallback_from"] = base
            return out
        except Exception as exc:
            last_exc = exc

    chrome_bin = find_chrome_executable() or "chrome"
    err_str = str(last_exc) if last_exc else "CDP probe failed"
    hint_port = port + 1 if "404" in err_str else port
    res: dict[str, Any] = {
        "ok": False,
        "cdp_url": base,
        "error": err_str,
        "chrome_detected": find_chrome_executable(),
        "launch_hint": (
            f'"{chrome_bin}" --remote-debugging-port={hint_port} '
            f'--user-data-dir="{Path(tempfile.gettempdir()) / f"flight-monitor-chrome-cdp-{hint_port}"}"'
        ),
    }
    if "404" in err_str:
        res["port_conflict_hint"] = (
            f"Port {port} responded with HTTP 404 (often occupied by another Chrome/process). "
            f"Try --cdp-url http://127.0.0.1:{hint_port} --launch-chrome."
        )
    return res


def launch_isolated_chrome(
    *,
    port: int = 9222,
    user_data_dir: Path | None = None,
    chrome_path: str | None = None,
    headless: bool = False,
    wait_seconds: float = 12.0,
) -> dict[str, Any]:
    """Launch an isolated local Chrome instance with remote debugging enabled (never touches user's default profile)."""
    chrome_bin = chrome_path or find_chrome_executable()
    if not chrome_bin:
        return {"ok": False, "error": "Chrome/Edge executable not found (set CHROME_PATH env var)."}
    prof_dir = user_data_dir or (Path(tempfile.gettempdir()) / f"flight-monitor-cdp-{port}")
    prof_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={int(port)}",
        f"--user-data-dir={str(prof_dir)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1440,960",
    ]
    if headless:
        cmd.append("--headless=new")
    cmd.append("about:blank")
    creationflags = 0
    if sys.platform.startswith("win"):
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    cdp_url = f"http://127.0.0.1:{int(port)}"
    deadline = time.monotonic() + float(wait_seconds)
    while time.monotonic() < deadline:
        pr = probe_cdp(cdp_url, timeout=1.5)
        if pr.get("ok"):
            pr["launched_pid"] = proc.pid
            pr["profile_dir"] = str(prof_dir)
            return pr
        time.sleep(0.5)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
    except Exception:
        pass
    return {"ok": False, "error": f"Chrome launched (pid={proc.pid}) but CDP {cdp_url} did not respond within {wait_seconds}s (process terminated)"}


_RESTRICTED_FARE_RE = re.compile(
    r"(?<![0-9])55\+(?![0-9])|\b(?:senior(?:\s+group)?|elderly|student|youth|member[\s-]*only|staff\s+fare|military)\b|"
    r"55\s*岁|老年团|长者票|学生票|学生特惠|青年票|会员专享|内部价",
    re.IGNORECASE,
)


def _url_has_captcha_challenge(url: str) -> bool:
    """True when a URL path/host/query explicitly points to a CAPTCHA/anti-bot challenge endpoint."""
    url_l = str(url or "").strip().lower()
    if not url_l:
        return False
    if any(
        tok in url_l
        for tok in (
            "/sorry/",
            "captcha-delivery",
            "datadome",
            "cf-chl",
            "challenge-platform",
            "challenges.cloudflare.com",
            "whaleguard",
            "px-captcha",
            "perimeterx",
        )
    ):
        return True
    try:
        parsed = urllib.parse.urlparse(url_l)
        path = parsed.path or ""
        query = parsed.query or ""
    except Exception:
        path = url_l
        query = ""
    if path == "/sorry" or path.startswith("/sorry/"):
        return True
    if re.search(r"(?:^|/)(?:re|h)?captcha(?:/|$|[._-])", path):
        return True
    if re.search(r"(?:^|&)(?:re|h)?captcha=(?:1|true|yes|required)\b", query):
        return True
    return False


def detect_page_status(
    title: str,
    body_text: str,
    url: str = "",
    *,
    error_text: str = "",
    has_captcha_dom: bool = False,
) -> tuple[str, str]:
    """Classify a rendered page into OK / OOPS_ERROR / BLOCKED_BY_CAPTCHA / LOGIN_WALL / BLOCKED_BY_ACCESS_DENIED / TRANSIENT_HTTP_ERROR / NAV_ERROR / EMPTY_PAGE."""
    raw_hay = f"{title}\n{body_text}"
    hay = raw_hay.lower()
    hay_captcha = _CAPTCHA_NEG_RE.sub(" ", raw_hay).lower()
    if has_captcha_dom or _url_has_captcha_challenge(url):
        return "BLOCKED_BY_CAPTCHA", "Anti-bot CAPTCHA/WAF DOM or challenge URL detected (strict halt; zero bypass)."
    if (
        any(p in hay_captcha for p in _CAPTCHA_PATTERNS)
        or _CLOUDFLARE_CHALLENGE_RE.search(hay_captcha)
        or ("access denied" in hay_captcha and ("reference #" in hay_captcha or "akamai" in hay_captcha or "edgesuite" in hay_captcha))
    ):
        return "BLOCKED_BY_CAPTCHA", "Anti-bot CAPTCHA/WAF challenge detected (strict halt; zero bypass)."
    if any(p in hay for p in _LOGIN_WALL_PATTERNS) and len(body_text.strip()) < 3000:
        return "LOGIN_WALL", "Login wall detected (strict halt; zero credential entry)."
    if re.search(
        r"\b(?:http\s*(?:error\s*)?(?:502|503|504)|504\s+gateway\s+time[\s-]*out|502\s+bad\s+gateway|503\s+service\s+(?:temporarily\s+)?unavailable|gateway\s+time[\s-]*out)\b",
        hay,
    ):
        return "TRANSIENT_HTTP_ERROR", "HTTP 502/503/504 transient gateway/service error detected (eligible for 1x backoff retry)."
    if re.search(r"\b(?:403\s*forbidden|http\s*(?:error\s*)?403|401\s*unauthorized|404\s*not\s*found)\b", hay) or (
        len(body_text.strip()) < 400 and re.search(r"\b(?:forbidden|access\s+denied)\b", hay)
    ):
        return "BLOCKED_BY_ACCESS_DENIED", "HTTP access denied / 403 / 404 page detected (non-transient; no retry)."
    if any(p in hay for p in _OOPS_PATTERNS):
        return "OOPS_ERROR", "Google Flights returned 'Oops, something went wrong' (retry with currency-free fallback URL)."
    if error_text:
        return "NAV_ERROR", f"Navigation error: {error_text}"
    if len(body_text.strip()) < 80:
        return "EMPTY_PAGE", "Page body too short / still loading."
    return "OK", ""


_SUPPORTED_CCY = {"JPY", "CNY", "USD", "EUR", "GBP", "HKD", "SGD", "AUD", "CAD"}
_MAX_FARE_BY_CCY = {
    "JPY": 2000000.0,
}


def detect_page_currency(
    body_text: str,
    *,
    url: str = "",
    explicit_hint: str = "",
) -> str:
    """Detect the active display currency (JPY/CNY/USD/EUR/GBP/...) from DOM hint, URL, or page text."""
    hint = str(explicit_hint or "").strip().upper()
    if hint in _SUPPORTED_CCY:
        return hint
    m_url = re.search(r"[?&](?:curr|currency)=([A-Za-z]{3})\b", url or "", re.IGNORECASE)
    if m_url:
        u_ccy = m_url.group(1).upper()
        if u_ccy in _SUPPORTED_CCY:
            return u_ccy
    txt = body_text or ""
    # Explicit footer / currency selector markers (Google Flights / Trip.com)
    if re.search(r"\b(?:JPY|JP¥)\b|Japanese\s+Yen|日本円|日元", txt, re.IGNORECASE):
        return "JPY"
    if re.search(r"\b(?:CNY|CN¥|RMB)\b|Chinese\s+Yuan|人民币", txt, re.IGNORECASE):
        return "CNY"
    if re.search(r"\bEUR\b|Euro\b|欧元", txt, re.IGNORECASE):
        return "EUR"
    if re.search(r"\bUSD\b|US\s*Dollar|美元", txt, re.IGNORECASE):
        return "USD"
    if re.search(r"\bGBP\b|British\s+Pound|英镑", txt, re.IGNORECASE):
        return "GBP"
    if re.search(r"\bHKD\b|Hong\s+Kong\s+Dollar|港币", txt, re.IGNORECASE):
        return "HKD"
    return ""


def extract_fare_hints_from_text(
    body_text: str,
    *,
    source: str,
    url: str = "",
    page_currency: str = "",
) -> list[dict[str, Any]]:
    """Extract lightweight fare hints (price + currency + snippet) with JPY/CNY/USD/EUR disambiguation."""
    hints: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    detected_ccy = detect_page_currency(body_text or "", url=url, explicit_hint=page_currency)
    # Match common price formats: JP¥51,885 / CN¥3,210 / ¥3,210 / US$450 / $450 / €390 / £350 / CNY 3,210 / JPY 51,885
    pat = re.compile(
        r"(?:(JP¥|CN¥|US\$|CA\$|AU\$|HK\$|S\$|¥|￥|\$|€|£)|(CNY|USD|EUR|GBP|JPY|HKD|SGD|AUD|CAD)\s*)\s*([0-9][0-9,]{1,7}(?:\.[0-9]{1,2})?)"
    )
    sym_map = {
        "JP¥": "JPY",
        "CN¥": "CNY",
        "US$": "USD",
        "$": "USD",
        "€": "EUR",
        "£": "GBP",
        "HK$": "HKD",
        "S$": "SGD",
        "AU$": "AUD",
        "CA$": "CAD",
    }
    for m in pat.finditer(body_text or ""):
        raw_sym = m.group(1) or ""
        raw_code = (m.group(2) or "").upper()
        raw_num = (m.group(3) or "").replace(",", "")
        try:
            val = float(raw_num)
        except Exception:
            continue
        if raw_sym in ("¥", "￥"):
            if detected_ccy in ("JPY", "CNY"):
                ccy = detected_ccy
            elif source == "Google Flights" and val >= 15000.0:
                ccy = "JPY"
            else:
                ccy = "CNY"
        else:
            ccy = sym_map.get(raw_sym, raw_code) or detected_ccy or "USD"
        min_hint_v = 1500.0 if ccy == "JPY" else 5.0
        max_v = _MAX_FARE_BY_CCY.get(ccy, 200000.0)
        if val < min_hint_v or val > max_v:
            continue
        key = (ccy, val)
        if key in seen:
            continue
        seen.add(key)
        ctx_start = max(0, m.start() - 160)
        ctx_end = min(len(body_text), m.end() + 120)
        snippet = re.sub(r"\s+", " ", (body_text[ctx_start:ctx_end] or "")).strip()
        hints.append(
            {
                "source": source,
                "currency": ccy,
                "price_orig": val,
                "snippet": snippet[:220],
            }
        )
        if len(hints) >= 8:
            break
    hints.sort(key=lambda x: (x["currency"], x["price_orig"]))
    return hints


_AIRLINE_NAME_TO_CODE: dict[str, str] = {
    "juneyao": "HO", "juneyao airlines": "HO", "china eastern": "MU", "china eastern airlines": "MU",
    "shanghai airlines": "FM", "air china": "CA", "china southern": "CZ", "china southern airlines": "CZ",
    "hainan airlines": "HU", "sichuan airlines": "3U", "xiamenair": "MF", "xiamen airlines": "MF",
    "tianjin airlines": "GS", "beijing capital airlines": "JD", "etihad": "EY", "etihad airways": "EY",
    "qatar airways": "QR", "emirates": "EK", "turkish airlines": "TK", "ajet": "VF", "pegasus": "PC",
    "air algerie": "AH", "air algérie": "AH", "egyptair": "MS", "saudia": "SV", "gulf air": "GF",
    "royal air maroc": "AT", "finnair": "AY", "lufthansa": "LH", "swiss": "LX", "austrian": "OS",
    "air france": "AF", "klm": "KL", "british airways": "BA", "virgin atlantic": "VS",
    "lot": "LO", "lot polish airlines": "LO", "air serbia": "JU", "aeroflot": "SU",
    "cathay pacific": "CX", "korean air": "KE", "asiana": "OZ", "eva air": "BR", "china airlines": "CI",
    "vietnam airlines": "VN", "thai airways": "TG", "singapore airlines": "SQ", "malaysia airlines": "MH",
    "scat": "DV", "air astana": "KC", "uzbekistan airways": "HY", "azerbaijan airlines": "J2",
}
_APPROX_TO_CNY: dict[str, float] = {
    "CNY": 1.0, "JPY": 0.048, "EUR": 7.85, "USD": 7.25, "GBP": 9.15,
    "HKD": 0.93, "SGD": 5.40, "AUD": 4.70, "CAD": 5.20,
}
_STUDENT_RESTRICTED_RE = re.compile(r"\b(?:student|youth)\b|学生|青年", re.IGNORECASE)
_TERMINAL_IATA_RE = re.compile(r"^([A-Z]{3})(?:\s+(?:T\d+[A-Z]?|Terminal\s*\w+|\d+[A-Z]?))?$", re.IGNORECASE)


def _norm_ws(s: str) -> str:
    return re.sub(r"[\s\u00a0\u202f]+", " ", (s or "")).strip()


def _parse_card_time_24h(t_str: str) -> tuple[str, int] | None:
    s = _norm_ws(t_str)
    m12 = re.match(r"^(\d{1,2}):(\d{2})\s*(AM|PM)(?:\s*\+(\d))?$", s, re.IGNORECASE)
    if m12:
        hh, mm, ap, off = int(m12.group(1)), int(m12.group(2)), m12.group(3).upper(), int(m12.group(4) or 0)
        if ap == "AM":
            hh = 0 if hh == 12 else hh
        elif hh != 12:
            hh += 12
        return f"{hh:02d}:{mm:02d}", off
    m24 = re.match(r"^(\d{1,2}):(\d{2})(?:\s*\+(\d))?$", s)
    if m24:
        hh, mm = int(m24.group(1)), int(m24.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}", int(m24.group(3) or 0)
    return None


def _add_days_iso(d_iso: str, days: int) -> str:
    try:
        return (date.fromisoformat(d_iso[:10]) + timedelta(days=int(days))).isoformat()
    except Exception:
        return d_iso[:10]


def guess_carrier_code(airline_text: str) -> str:
    low = _norm_ws(airline_text).lower()
    for k, code in sorted(_AIRLINE_NAME_TO_CODE.items(), key=lambda kv: -len(kv[0])):
        if k in low:
            return code
    return "XX"


_NON_AIRPORT_3LETTER: set[str] = {
    "CNY", "RMB", "USD", "EUR", "GBP", "JPY", "HKD", "SGD", "AUD", "CAD",
    "KRW", "CHF", "TRY", "AED", "QAR", "SAR", "THB", "MYR", "TWD", "PLN",
    "CZK", "HUF", "RON", "SEK", "NOK", "DKK", "INR", "NZD", "PHP", "IDR",
    "VND", "ZAR", "MXN", "BRL", "CO2", "MIN", "HRS", "UTC", "GMT", "VIA",
    "NON", "DIR", "BAG", "TAX", "FEE", "INC", "NOT", "OFF", "PER", "WAY",
    "ONE", "DAY", "AVG", "LOW", "EST", "ALL", "NEW", "MAX", "STD", "ECO",
    "BIZ", "AIR", "FLY", "JET", "ADD", "FOR", "THE", "AND", "OUT", "HRS",
}

_CARD_PRICE_TOKEN_RE = re.compile(
    r"(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|\b(?:CNY|RMB|JPY|EUR|USD|GBP|HKD|SGD|AUD|CAD)(?![A-Za-z]))\s*([0-9][0-9,]{0,7}(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)

_CARD_INCLUDED_BAG_PHRASE_RE = re.compile(
    r"\b(?:incl(?:uding|\.)?\s+(?:\d+\s+)?(?:free\s+)?(?:checked|hold|carry[\s-]*on)\s+bag(?:gage)?|"
    r"(?:\d+\s+)?(?:free\s+)?(?:checked|hold|carry[\s-]*on)\s+bag(?:gage)?\s+included|"
    r"free\s+(?:checked|hold)\s+bag(?:gage)?)\b|"
    r"含(?:\d+件)?(?:免费)?托运(?:行李)?|免费托运(?:行李)?",
    re.IGNORECASE,
)

_CARD_ADDON_FEE_HEADING_RE = re.compile(
    r"\b(?:(?:checked\s+)?bag(?:gage)?\s*(?:fees?|costs?|prices?|surcharges?|add[\s-]*ons?)|"
    r"carry[\s-]*on\s*(?:fees?|costs?|prices?)|seat\s*(?:selection\s+)?fees?|paid\s+seat(?:ing)?|"
    r"add[\s-]*on\s*fees?|extra\s+bag(?:gage)?(?:\s*fees?)?)\b|"
    r"托运费|行李费|加购行李|加购托运|选座费",
    re.IGNORECASE,
)

_CARD_STANDALONE_ADDON_HEADING_RE = re.compile(
    r"(?:seat\s+selection|选座)(?:\s*\([^)]*\))?\s*:?",
    re.IGNORECASE,
)

_CARD_ADDON_FEE_POLICY_OR_FREE_RE = re.compile(
    r"\b(?:free|complimentary|included|incl\.?|applies|apply|applicable|may\s+apply|"
    r"not\s+included|unavailable|not\s+available|additional\s+charges?|varies|vary|see\s+details|policy)\b|"
    r"免费|包含|另计|可能收取|视航司|不含|不可选",
    re.IGNORECASE,
)

_CARD_PRIMARY_TICKET_KW_RE = re.compile(
    r"\b(?:total\s+(?:price|fare|due|amount|to\s+pay)|grand\s+total|flight\s+total|ticket\s+(?:price|total))\b|"
    r"含税总价|机票总价|订单总价|应付总价|总价",
    re.IGNORECASE,
)

_CARD_PAREN_FEE_POLICY_RE = re.compile(
    r"[\(（][^()（）]*\bfees?\s+(?:may\s+)?appl(?:y|ies)\b[^()（）]*[\)）]",
    re.IGNORECASE,
)

_CARD_INCL_OR_FREE_FEE_NOTE_RE = re.compile(
    r"[\(（][^()（）]*(?:"
    r"\b(?:no|zero|free|without|incl(?:uding|\.)?)\b[^()（）]*\bfees?\b|"
    r"\bfees?\s+(?:are\s+)?(?:included|waived|free)\b|"
    r"已含[^()（）]*费|含[^()（）]*(?:服务费|手续费|预订费|税费)|免[^()（）]*费|无[^()（）]*费"
    r")[^()（）]*[\)）]|"
    r"\bno\s+(?:booking|service|payment|card|admin(?:istration)?|handling|change|cancel(?:lation)?|refund|rebook(?:ing)?|reissue|hidden)\s+fees?\b",
    re.IGNORECASE,
)

_CARD_TRAILING_FEE_POLICY_RE = re.compile(
    r"(?:[-–—,;|·•]\s*(?:additional\s+|extra\s+|other\s+)?|\s+(?:additional|extra)\s+)fees?\s+(?:may\s+)?appl(?:y|ies)\b[^0-9]*$",
    re.IGNORECASE,
)

_CARD_INCL_TAX_SURCHARGE_RE = re.compile(
    r"\b(?:incl(?:uding|\.)?\s+(?:all\s+)?(?:taxes?(?:\s*(?:,|&|and)\s*(?:fees?|surcharges?))*|surcharges?)|"
    r"taxes?(?:\s*(?:&|and)\s*(?:fees?|surcharges?))*\s+included)\b|含税",
    re.IGNORECASE,
)

_CARD_EXCL_TAX_RE = re.compile(
    r"\b(?:excl\.?\s*tax(?:es)?|excluding\s+tax(?:es)?|before\s+tax(?:es)?|plus\s+tax(?:es)?|without\s+tax(?:es)?)\b|"
    r"不含税|未含税|税前",
    re.IGNORECASE,
)

_CARD_TAX_BREAKDOWN_RE = re.compile(
    r"^(?:taxes?(?:\s*(?:&|and)\s*fees?)?|airport\s+taxes?|government\s+taxes?|fuel\s+surcharges?|税费|税项)\b",
    re.IGNORECASE,
)

_CARD_TAX_BREAKDOWN_HEADING_RE = re.compile(
    r"(?:taxes?(?:\s*(?:&|and)\s*fees?)?|airport\s+taxes?|government\s+taxes?|fuel\s+surcharges?|税费|税项)\s*:?",
    re.IGNORECASE,
)

_CARD_DIRECTION_TAG_RE = re.compile(r"\b(?:one[\s-]*way|round[\s-]*trip)\b|单程|往返", re.IGNORECASE)
_CARD_FEE_POLICY_WORD_RE = re.compile(r"\bfees?\s+(?:may\s+)?appl(?:y|ies)\b|另计|可能收取", re.IGNORECASE)
_CARD_FREE_WORD_RE = re.compile(r"\b(?:free|complimentary|included|incl\.?)\b|免费|包含", re.IGNORECASE)

_CARD_NON_PRIMARY_PRICE_LINE_RE = re.compile(
    r"\b(?:bag(?:gage)?\s*(?:fees?|costs?|surcharges?|add[\s-]*ons?)|checked\s+bag(?:gage)?\s*(?:fees?|costs?|surcharges?|add[\s-]*ons?)|"
    r"carry[\s-]*on\s*(?:fees?|costs?)|seat\s+select(?:ion)?(?:\s*fees?)?|seat\s+fees?|"
    r"(?:booking|service|payment|card|admin(?:istration)?|handling|change|cancel(?:lation)?|refund|rebook(?:ing)?|reissue|no[\s-]*show|upgrade|priority|boarding|meal|wi[\s-]*fi|lounge|insurance)\s+fees?|"
    r"upgrade|priority|extra\s+bag|add[\s-]*on|"
    r"coupon|discount|cashback|save|off|was|originally|emissions?|co2e?|fees?\s+(?:may\s+)?appl(?:y|ies)|surcharges?|per\s+bag)\b|"
    r"托运费|行李费|加购|另购|另付|手续费|服务费|预订费|改签费|退票费|变更费|立减|优惠|返现|原价|划线价|省\s*[¥￥$€£]",
    re.IGNORECASE,
)

_CARD_BAG_ONLY_WORD_RE = re.compile(
    r"\b(?:checked\s+bag(?:gage)?|bag(?:gage)?|carry[\s-]*on|hold\s+bag|luggage)\b|托运|行李",
    re.IGNORECASE,
)

_CARD_PRIMARY_FARE_NOISE_RE = re.compile(
    r"\b(?:round[\s-]*trip|one[\s-]*way|per\s+person|from|grand|total|price|fare|avg|lowest|cheapest|incl\.?\s*tax(?:es)?|taxes?\s+included)\b|"
    r"往返|单程|起|含税|每人|最低|总价|[\s·•|/:()\[\],\-–—]",
    re.IGNORECASE,
)

_CARD_SYM_TO_CCY: dict[str, str] = {
    "CN¥": "CNY", "CNY": "CNY", "RMB": "CNY",
    "JP¥": "JPY", "JPY": "JPY",
    "€": "EUR", "EUR": "EUR",
    "US$": "USD", "$": "USD", "USD": "USD",
    "£": "GBP", "GBP": "GBP",
    "HK$": "HKD", "HKD": "HKD",
    "S$": "SGD", "SGD": "SGD",
    "AU$": "AUD", "AUD": "AUD",
    "CA$": "CAD", "CAD": "CAD",
}


def _extract_card_baggage_status(lines: list[str], *, default_note: str) -> tuple[bool | None, str]:
    """Shared clause-aware checked-baggage parser for Google Flights and Trip.com cards."""
    from ranking_engine import ticket_has_checked_baggage

    bag_lines = [
        ln for ln in (lines or [])
        if re.search(r"bag(?:gage)?|checked|hold\s+bag|luggage|carry[\s-]*on|cabin\s*bag|托运|行李|手提", ln, re.IGNORECASE)
    ]
    if not bag_lines:
        return None, default_note
    bag_blob = " | ".join(bag_lines)
    has_checked = bool(ticket_has_checked_baggage({"baggage_summary": bag_blob}))
    if not has_checked:
        for bl in bag_lines:
            if re.search(r"\b(?:no|not|without|excl\.?|excluding)\b|不含|无免费|无托运|不包含", bl, re.IGNORECASE):
                continue
            if re.search(
                r"\b(?:incl(?:uding|\.)?\s+(?:\d+\s+)?(?:free\s+)?(?:checked|hold)\s+bag(?:gage)?|"
                r"(?:\d+\s+)?(?:free\s+)?(?:checked|hold)\s+bag(?:gage)?\s+included|"
                r"free\s+(?:checked|hold)\s+bag(?:gage)?)\b|"
                r"含(?:\d+件)?(?:免费)?托运(?:行李)?|免费托运(?:行李)?",
                bl,
                re.IGNORECASE,
            ):
                has_checked = True
                break
    return has_checked, bag_blob[:180]


def _extract_primary_card_price(
    lines: list[str],
    *,
    page_currency: str = "",
    default_ccy: str = "",
    prefer_last: bool = True,
) -> tuple[str, float] | None:
    """Extract the primary ticket fare (currency, amount) using pre-extraction policy cleaning and explicit-total priority."""
    explicit_primary_cands: list[tuple[str, float]] = []
    standalone_cands: list[tuple[str, float]] = []
    inline_cands: list[tuple[str, float]] = []
    after_policy_cands: list[tuple[str, float]] = []
    excl_tax_cands: list[tuple[str, float]] = []
    page_ccy_u = (page_currency or "").strip().upper()
    def_ccy_u = (default_ccy or "").strip().upper()
    pending_addon_fee = False
    pending_tax_breakdown = False
    after_policy_addon = False

    for ln in lines or []:
        if not ln:
            pending_addon_fee = False
            pending_tax_breakdown = False
            after_policy_addon = False
            continue
        raw_stripped = ln.strip()
        # Step A: Clean parenthetical fee-policy notes (e.g. "(CNY 149 bag fee applies)"), included/waived/free fee notes
        # (e.g. "(booking fee included)", "(no booking fees)", "(已含服务费)"), and trailing unpriced fee-policy notices BEFORE extracting price tokens!
        ln_clean = _CARD_PAREN_FEE_POLICY_RE.sub(" ", ln)
        ln_clean = _CARD_INCL_OR_FREE_FEE_NOTE_RE.sub(" ", ln_clean)
        ln_clean = _CARD_TRAILING_FEE_POLICY_RE.sub("", ln_clean).strip()
        if not ln_clean:
            pending_addon_fee = False
            pending_tax_breakdown = False
            after_policy_addon = False
            continue
        has_incl_bag = bool(_CARD_INCLUDED_BAG_PHRASE_RE.search(ln_clean))
        matches = list(_CARD_PRICE_TOKEN_RE.finditer(ln_clean))
        if matches and (
            _CARD_TAX_BREAKDOWN_RE.match(raw_stripped)
            and not _CARD_PRIMARY_TICKET_KW_RE.search(raw_stripped)
            and not _CARD_INCL_TAX_SURCHARGE_RE.search(raw_stripped)
        ):
            pending_addon_fee = False
            after_policy_addon = False
            pending_tax_breakdown = False
            continue
        if not matches:
            if _CARD_TAX_BREAKDOWN_HEADING_RE.fullmatch(raw_stripped):
                pending_tax_breakdown = True
                pending_addon_fee = False
                after_policy_addon = False
                continue
            pending_tax_breakdown = False
            # Check add-on heading & free/policy guards against RAW `ln` so "Seat selection (fees apply)" is recognized as policy, not bare heading!
            is_addon_heading = bool(
                not _CARD_ADDON_FEE_POLICY_OR_FREE_RE.search(raw_stripped)
                and (
                    _CARD_STANDALONE_ADDON_HEADING_RE.fullmatch(raw_stripped)
                    or _CARD_ADDON_FEE_HEADING_RE.search(raw_stripped)
                )
            )
            if not has_incl_bag and len(raw_stripped) <= 48 and is_addon_heading:
                pending_addon_fee = True
                after_policy_addon = False
            else:
                pending_addon_fee = False
                is_non_free_policy_addon = bool(
                    not has_incl_bag
                    and not _CARD_FREE_WORD_RE.search(raw_stripped)
                    and _CARD_FEE_POLICY_WORD_RE.search(raw_stripped)
                    and (
                        _CARD_ADDON_FEE_HEADING_RE.search(raw_stripped)
                        or _CARD_BAG_ONLY_WORD_RE.search(raw_stripped)
                        or re.search(r"\bseat\s+selection\b|选座", raw_stripped, re.IGNORECASE)
                    )
                )
                after_policy_addon = is_non_free_policy_addon
            continue
        was_after_policy_addon = after_policy_addon
        after_policy_addon = False
        is_excl_tax = bool(_CARD_EXCL_TAX_RE.search(ln_clean))
        has_primary_kw = bool(_CARD_PRIMARY_TICKET_KW_RE.search(ln_clean))
        is_explicit_primary = (not is_excl_tax) and bool(has_primary_kw or _CARD_INCL_TAX_SURCHARGE_RE.search(ln_clean))
        if pending_tax_breakdown:
            pending_tax_breakdown = False
            if not is_explicit_primary:
                continue
        if pending_addon_fee:
            # Immediate price line following a heading-only add-on fee label (e.g. "Checked bag fees\nCNY 129" or "Seat selection (optional)\nCNY 120"),
            # UNLESS the line itself explicitly carries a non-tax-excluded primary ticket total keyword (e.g. "Total price CNY 1200").
            pending_addon_fee = False
            if not (has_primary_kw and not is_excl_tax):
                continue
        ln_for_non_primary = _CARD_INCL_TAX_SURCHARGE_RE.sub(" ", ln_clean)
        if _CARD_NON_PRIMARY_PRICE_LINE_RE.search(ln_for_non_primary) or (
            not has_incl_bag and _CARD_BAG_ONLY_WORD_RE.search(ln_for_non_primary)
        ):
            continue
        valid_in_ln: list[tuple[str, float, re.Match[str]]] = []
        for m in matches:
            prefix = ln_clean[: m.start()].rstrip()
            if prefix.endswith(("+", "-")):
                continue
            raw_sym = m.group(1)
            raw_u = raw_sym.upper()
            try:
                val = float(m.group(2).replace(",", ""))
            except Exception:
                continue
            if raw_sym in ("¥", "￥"):
                ccy = page_ccy_u or def_ccy_u or ("JPY" if val >= 15000.0 else "CNY")
            else:
                ccy = _CARD_SYM_TO_CCY.get(raw_sym) or _CARD_SYM_TO_CCY.get(raw_u) or page_ccy_u or def_ccy_u
            if ccy and 0.0 < val <= _MAX_FARE_BY_CCY.get(ccy, 200000.0):
                valid_in_ln.append((ccy, val, m))
        if not valid_in_ln:
            continue
        chosen = valid_in_ln[-1] if prefer_last else valid_in_ln[0]
        if is_excl_tax:
            excl_tax_cands.append((chosen[0], chosen[1]))
            continue
        if is_explicit_primary:
            explicit_primary_cands.append((chosen[0], chosen[1]))
            continue
        if was_after_policy_addon and not _CARD_DIRECTION_TAG_RE.search(ln_clean):
            after_policy_cands.append((chosen[0], chosen[1]))
            continue
        # Standalone price line (including "CNY 1200 incl. checked baggage", "CNY1200", "€29", "HK$500") takes priority over noisy inline prices
        remainder = _CARD_PRICE_TOKEN_RE.sub("", ln_clean)
        remainder = _CARD_INCL_TAX_SURCHARGE_RE.sub("", remainder)
        if has_incl_bag:
            remainder = _CARD_INCLUDED_BAG_PHRASE_RE.sub("", remainder)
        remainder = _CARD_PRIMARY_FARE_NOISE_RE.sub("", remainder).strip()
        if not remainder:
            standalone_cands.append((chosen[0], chosen[1]))
        else:
            inline_cands.append((chosen[0], chosen[1]))

    # 5-tier priority ladder: Explicit Primary/Tax-Included > Standalone > Inline > After-Policy > Tax-Excluded Fallback
    if explicit_primary_cands:
        return explicit_primary_cands[-1] if prefer_last else explicit_primary_cands[0]
    if standalone_cands:
        return standalone_cands[-1] if prefer_last else standalone_cands[0]
    if inline_cands:
        return inline_cands[-1] if prefer_last else inline_cands[0]
    if after_policy_cands:
        return after_policy_cands[-1] if prefer_last else after_policy_cands[0]
    if excl_tax_cands:
        return excl_tax_cands[-1] if prefer_last else excl_tax_cands[0]
    return None


def _extract_card_flight_no(lines: list[str]) -> str:
    for ln in lines or []:
        if re.search(r"co2e?|emissions?|kg\b", ln, re.IGNORECASE):
            continue
        for m in re.finditer(r"\b([A-Z]{2}\s*\d{2,4}|[0-9][A-Z]\s*\d{2,4}|[A-Z][0-9]\s*\d{2,4})\b", ln):
            tok = re.sub(r"\s+", "", m.group(1).upper())
            if not re.match(r"^(?:T\d|CO2|HR|MN)", tok):
                return tok
    return ""


def _extract_via_airport_codes(
    text: str,
    *,
    dep_iata: str,
    arr_iata: str,
    airports_db: dict[str, Any] | None = None,
) -> list[str]:
    """Extract genuine 3-letter transfer airport IATA codes while rejecting currency codes (CNY/USD/EUR) and non-airport tokens."""
    if not text:
        return []
    # Reject pure price lines (e.g. "CNY 1200", "EUR 29", "USD 450")
    if _CARD_PRICE_TOKEN_RE.search(text):
        cleaned = _CARD_PRICE_TOKEN_RE.sub(" ", text)
    else:
        cleaned = text
    out_v: list[str] = []
    for c in re.findall(r"\b([A-Z]{3})\b", cleaned):
        if c in (dep_iata, arr_iata) or c in _NON_AIRPORT_3LETTER:
            continue
        if airports_db is not None and c not in airports_db:
            continue
        if c not in out_v:
            out_v.append(c)
    return out_v


def parse_google_flights_cards(
    raw_cards: list[str],
    dep_date: str,
    page_currency: str = "",
    *,
    allowed_arr_iatas: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse structured flight cards from Google Flights DOM (`li` elements) without page-lowest misbinding."""
    try:
        from time_gate import load_airports

        ap_db: dict[str, Any] | None = load_airports()
    except Exception:
        ap_db = None

    out: list[dict[str, Any]] = []
    allow_arr = {a.strip().upper() for a in (allowed_arr_iatas or set()) if a and len(a.strip()) == 3}
    for raw in raw_cards or []:
        lines = [_norm_ws(x) for x in (raw or "").splitlines() if _norm_ws(x)]
        if len(lines) < 4 or any("price unavailable" in ln.lower() for ln in lines):
            continue
        m_both = re.search(
            r"(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)\s*[–\-—]\s*(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?(?:\s*\+\d)?)",
            " ".join(lines[:4]),
            re.IGNORECASE,
        )
        if not m_both:
            continue
        p1, p2 = _parse_card_time_24h(m_both.group(1)), _parse_card_time_24h(m_both.group(2))
        if not p1 or not p2:
            continue
        dep_hm, _ = p1
        arr_hm, arr_off = p2

        dep_iata = arr_iata = ""
        for ln in lines:
            m_rt = re.match(r"^([A-Z]{3})\s*[–\-—]\s*([A-Z]{3})$", ln)
            if m_rt:
                dep_iata, arr_iata = m_rt.group(1), m_rt.group(2)
                break
        if not dep_iata or not arr_iata or (allow_arr and arr_iata not in allow_arr):
            continue

        primary_price = _extract_primary_card_price(lines, page_currency=page_currency, prefer_last=True)
        if primary_price is None:
            continue
        ccy, price_val = primary_price

        stops: int | None = None
        via_codes: list[str] = []
        is_self = any(
            re.search(r"self[\s-]*transfer|separate\s+tickets?|自转|单独出票|分开出票|非联程", ln, re.IGNORECASE)
            and not re.search(r"\bno\s+(?:self[\s-]*transfer|separate\s+tickets?)\b|非自转", ln, re.IGNORECASE)
            for ln in lines
        )
        for idx_l, ln in enumerate(lines):
            if re.match(r"^(?:non[\s-]*stop|direct|直飞|无经停)(?:\b|$)", ln, re.IGNORECASE):
                stops = 0
                break
            m_st = re.search(r"\b(\d+)\s*stops?\b|(\d+)\s*次(?:中转|经停)", ln, re.IGNORECASE)
            if m_st:
                stops = int(m_st.group(1) or m_st.group(2) or 1)
                via_codes = _extract_via_airport_codes(ln, dep_iata=dep_iata, arr_iata=arr_iata, airports_db=ap_db)
                if len(via_codes) < stops and idx_l + 1 < len(lines):
                    next_ln = lines[idx_l + 1]
                    if (
                        not _CARD_PRICE_TOKEN_RE.search(next_ln)
                        and not _CARD_NON_PRIMARY_PRICE_LINE_RE.search(next_ln)
                        and not re.match(r"^[A-Z]{3}\s*[–\-—]\s*[A-Z]{3}$", next_ln)
                    ):
                        for c_v in _extract_via_airport_codes(next_ln, dep_iata=dep_iata, arr_iata=arr_iata, airports_db=ap_db):
                            if c_v not in via_codes:
                                via_codes.append(c_v)
                break

        dur_min = 0
        for ln in lines:
            m_d = re.match(r"^(?:(\d+)\s*(?:hr|h|小时))?\s*(?:(\d+)\s*(?:min|m|分钟|分))?$", ln, re.IGNORECASE)
            if m_d and (m_d.group(1) or m_d.group(2)):
                dur_min = int(m_d.group(1) or 0) * 60 + int(m_d.group(2) or 0)
                break

        airline_txt = ""
        for ln in lines[1:8]:
            ln_s = ln.strip()
            if len(ln_s) < 2 or re.fullmatch(r"[\s–\-—·•|/+0-9,.:]+", ln_s):
                continue
            if not re.search(r"\d{1,2}:\d{2}|[A-Z]{3}\s*[–\-—]\s*[A-Z]{3}|\b(?:hr|min|nonstop|stop|kg|co2e?|emissions?|avoid|separate tickets|checked|baggage|carry-on)\b|self transfer|直飞|经停|排放|托运|行李", ln_s, re.IGNORECASE):
                airline_txt = ln_s
                break

        has_checked_bag, bag_note = _extract_card_baggage_status(
            lines,
            default_note="Verify baggage on airline/OTA (Google Flights Cheapest L1/L2)",
        )
        flight_no = _extract_card_flight_no(lines)

        out.append({
            "source": "Google Flights", "dep_iata": dep_iata, "arr_iata": arr_iata,
            "dep_date": dep_date[:10], "dep_hm": dep_hm, "arr_hm": arr_hm,
            "arr_date": _add_days_iso(dep_date[:10], arr_off), "arr_offset": arr_off,
            "stops": stops, "stops_unconfirmed": stops is None, "via_iatas": via_codes, "duration_min": dur_min,
            "airline": airline_txt or "Airline", "carrier_code": guess_carrier_code(airline_txt),
            "flight_no": flight_no,
            "self_transfer": is_self, "checked_bag": has_checked_bag,
            "bag_note": bag_note,
            "currency": ccy, "price_orig": price_val,
        })
    return out


def parse_trip_com_cards(
    raw_cards: list[str],
    dep_date: str,
    *,
    expected_dep_iata: str = "",
    allowed_dep_iatas: set[str] | None = None,
    allowed_arr_iatas: set[str] | None = None,
    page_currency: str = "CNY",
) -> list[dict[str, Any]]:
    """Parse structured Trip.com `.f-info-head` cards, filtering Student/Youth/Senior fares, pinned cross-airports, and terminal suffixes."""
    try:
        from time_gate import load_airports

        ap_db: dict[str, Any] | None = load_airports()
    except Exception:
        ap_db = None

    out: list[dict[str, Any]] = []
    exp_dep = expected_dep_iata.strip().upper() if len(expected_dep_iata.strip()) == 3 else ""
    allow_dep = {a.strip().upper() for a in (allowed_dep_iatas or set()) if a and len(a.strip()) == 3}
    allow_arr = {a.strip().upper() for a in (allowed_arr_iatas or set()) if a and len(a.strip()) == 3}
    default_ccy = (page_currency or "CNY").strip().upper() or "CNY"

    for raw in raw_cards or []:
        txt = _norm_ws(raw)
        if _STUDENT_RESTRICTED_RE.search(txt) or _RESTRICTED_FARE_RE.search(txt):
            continue
        lines = [_norm_ws(x) for x in (raw or "").splitlines() if _norm_ws(x)]
        if len(lines) < 5:
            continue
        times_idx = [i for i, ln in enumerate(lines) if re.match(r"^\d{2}:\d{2}$", ln)]
        if len(times_idx) < 2:
            continue
        i1, i2 = times_idx[0], times_idx[1]
        dep_hm, arr_hm = lines[i1], lines[i2]

        dep_iata = ""
        for cand_ln in lines[i1 + 1 : min(len(lines), i1 + 3)]:
            m_d1 = _TERMINAL_IATA_RE.match(cand_ln)
            if m_d1:
                dep_iata = m_d1.group(1).upper()
                break
        arr_iata = ""
        arr_off = 0
        for cand_ln in lines[i2 + 1 : min(len(lines), i2 + 4)]:
            m_o = re.match(r"^\+(\d)$", cand_ln)
            if m_o:
                arr_off = int(m_o.group(1))
                continue
            if not arr_iata:
                m_a1 = _TERMINAL_IATA_RE.match(cand_ln)
                if m_a1:
                    arr_iata = m_a1.group(1).upper()
        if (
            not dep_iata
            or not arr_iata
            or (exp_dep and dep_iata != exp_dep)
            or (allow_dep and dep_iata not in allow_dep)
            or (allow_arr and arr_iata not in allow_arr)
        ):
            continue

        primary_price = _extract_primary_card_price(
            lines[i2:],
            page_currency=default_ccy,
            default_ccy=default_ccy,
            prefer_last=False,
        )
        if primary_price is None:
            continue
        ccy, price_val = primary_price
        if price_val <= 0.0 or price_val > _MAX_FARE_BY_CCY.get(ccy, 200000.0):
            continue

        has_checked_bag, bag_note = _extract_card_baggage_status(
            lines,
            default_note="Verify checked baggage on Trip.com (no baggage badge on card)",
        )
        airline_lines = [ln for ln in lines[:i1] if not re.search(r"cheapest|lowest|included|co2e|operated by|self-transfer|carry-on|低价|含托运", ln, re.IGNORECASE)]
        airline_txt = airline_lines[0] if airline_lines else "Airline"
        flight_no = _extract_card_flight_no(lines)

        mid_blob = " ".join(lines[i1 + 1 : i2])
        if re.search(r"\bnon[\s-]*stop\b|\bdirect\b|直飞", mid_blob, re.IGNORECASE):
            stops = 0
        else:
            m_st = re.search(r"(\d+)\s*stops?|(\d+)\s*次(?:中转|经停)", mid_blob, re.IGNORECASE)
            stops = int(m_st.group(1) or m_st.group(2)) if m_st else 1
        via_codes = [
            c for c in _extract_via_airport_codes(mid_blob, dep_iata=dep_iata, arr_iata=arr_iata, airports_db=ap_db)
            if not re.match(r"^T\d", c)
        ]
        is_self = bool(
            re.search(r"self[- ]transfer|separate\s+tickets?|自转|非联程", txt, re.IGNORECASE)
            and not re.search(r"\bno\s+(?:self[- ]transfer|separate\s+tickets?)\b|非自转", txt, re.IGNORECASE)
        )
        m_d = re.search(r"(?:(\d+)\s*(?:h|hr|小时))?\s*(?:(\d+)\s*(?:m|min|分))?", mid_blob, re.IGNORECASE)
        dur_min = (int(m_d.group(1) or 0) * 60 + int(m_d.group(2) or 0)) if (m_d and (m_d.group(1) or m_d.group(2))) else 0

        out.append({
            "source": "Trip.com", "dep_iata": dep_iata, "arr_iata": arr_iata,
            "dep_date": dep_date[:10], "dep_hm": dep_hm, "arr_hm": arr_hm,
            "arr_date": _add_days_iso(dep_date[:10], arr_off), "arr_offset": arr_off,
            "stops": stops, "stops_unconfirmed": False, "via_iatas": via_codes, "duration_min": dur_min,
            "airline": airline_txt, "carrier_code": guess_carrier_code(airline_txt),
            "flight_no": flight_no,
            "self_transfer": is_self, "checked_bag": has_checked_bag, "bag_note": bag_note,
            "currency": ccy, "price_orig": price_val,
        })
    return out


def _is_trip_cheapest_tab_class_active(
    class_name: str = "",
    *,
    aria_selected: str | None = None,
    aria_pressed: str | None = None,
    data_active: str | None = None,
) -> bool:
    """Strict Trip.com Cheapest tab active-state classifier (rejects inactive/unselected/flex-container; explicit false wins)."""
    if aria_selected == "false" or aria_pressed == "false":
        return False
    if aria_selected == "true" or aria_pressed == "true":
        return True
    da = str(data_active or "").strip().lower()
    if da in ("false", "0"):
        return False
    if da in ("true", "1"):
        return True
    tokens = [t for t in str(class_name or "").strip().split() if t]
    if any(
        re.fullmatch(r"(?:inactive|unselected|disabled|is-inactive|not-selected)", t, re.IGNORECASE)
        or re.search(r"(?:^|[-_])(?:inactive|unselected)(?:$|[-_])", t, re.IGNORECASE)
        for t in tokens
    ):
        return False
    return any(
        re.fullmatch(r"(?:active|selected|current|checked|is-active|is-selected|sort-active|tab-active|on|cur)", t, re.IGNORECASE)
        or re.search(r"(?:^|[-_])(?:active|selected|current|checked)(?:$|[-_])", t, re.IGNORECASE)
        for t in tokens
    )


def _prepare_trip_com_cheapest_view(ws: CDPWebSocket, *, settle_seconds: float = 2.0) -> dict[str, Any]:
    """Uncheck pre-selected Nonstop/Checked-baggage filters, verify reset, click Cheapest `.sort-type`, and read `.f-info-head` cards."""
    try:
        ws.call(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                    const selectedBoxes = Array.from(document.querySelectorAll('.fi-icon_checkbox_selected, input[type="checkbox"]:checked, [role="checkbox"][aria-checked="true"]'));
                    for (const box of selectedBoxes) {
                        const row = box.closest('label, li, div') || box.parentElement;
                        const t = row ? (row.innerText || '').trim() : '';
                        if (/nonstop|direct|checked baggage|直飞|仅直飞|托运|含托运/i.test(t) && t.length < 90) box.click();
                    }
                    const tabs = Array.from(document.querySelectorAll('.sort-type'));
                    const cheap = tabs.find(e => /cheapest|lowest|低价|价格最低/i.test(e.innerText || ''));
                    if (cheap) {
                        cheap.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                        cheap.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                        cheap.click();
                    }
                    window.scrollTo(0, 480);
                    return tabs.map(e => (e.innerText || '').trim()).join(' | ');
                })()""",
                "returnByValue": True,
            },
            timeout=10.0,
        )
    except Exception as exc:
        return {"heads": [], "sort_tabs": [], "reset_confirmed": False, "remaining_active_filters": [], "error": str(exc)}
    if settle_seconds > 0:
        time.sleep(settle_seconds)
    try:
        ev_tr = ws.call(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                    const remaining = [];
                    const selectedBoxes = Array.from(document.querySelectorAll('.fi-icon_checkbox_selected, input[type="checkbox"]:checked, [role="checkbox"][aria-checked="true"]'));
                    for (const box of selectedBoxes) {
                        const row = box.closest('label, li, div') || box.parentElement;
                        const t = row ? (row.innerText || '').trim() : '';
                        if (/nonstop|direct|checked baggage|直飞|仅直飞|托运|含托运/i.test(t) && t.length < 90) remaining.push(t);
                    }
                    const heads = Array.from(document.querySelectorAll('.f-info-head')).map(e => (e.innerText || '').trim()).filter(t => t.length > 25 && t.length < 520);
                    const sortEls = Array.from(document.querySelectorAll('.sort-type'));
                    const sortTabs = sortEls.map(e => (e.innerText || '').trim());
                    const cheapEl = sortEls.find(e => /cheapest|lowest|低价|价格最低/i.test(e.innerText || ''));
                    const _isCheapTabActive = (el) => {
                        if (!el) return false;
                        const ariaSel = el.getAttribute('aria-selected');
                        const ariaPre = el.getAttribute('aria-pressed');
                        if (ariaSel === 'false' || ariaPre === 'false') return false;
                        if (ariaSel === 'true' || ariaPre === 'true') return true;
                        const dataAct = (el.getAttribute('data-active') || el.getAttribute('data-selected') || '').toLowerCase();
                        if (dataAct === 'false' || dataAct === '0') return false;
                        if (dataAct === 'true' || dataAct === '1') return true;
                        const clsTokens = String(el.className || '').trim().split(/\\s+/).filter(Boolean);
                        if (clsTokens.some(t => /^(?:inactive|unselected|disabled|is-inactive|not-selected)$/i.test(t) || /(?:^|[-_])(?:inactive|unselected)(?:$|[-_])/i.test(t))) return false;
                        return clsTokens.some(t => /^(?:active|selected|current|checked|is-active|is-selected|sort-active|tab-active|on|cur)$/i.test(t) || /(?:^|[-_])(?:active|selected|current|checked)(?:$|[-_])/i.test(t));
                    };
                    const cheapestActive = _isCheapTabActive(cheapEl);
                    const _isVisibleActive = (el) => {
                        if (!el) return false;
                        if (el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
                        const cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
                        if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') === 0)) return false;
                        const r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
                        if (r && r.width <= 1 && r.height <= 1) return false;
                        return true;
                    };
                    const strictCap = Array.from(document.querySelectorAll('iframe[src*="turnstile"], iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="datadome"], iframe[src*="captcha-delivery"], .cf-turnstile, .g-recaptcha, .h-captcha, #cf-challenge-running')).some(_isVisibleActive);
                    const genericCap = Array.from(document.querySelectorAll('[id*="captcha" i], [class*="captcha" i]')).some(el => _isVisibleActive(el) && (el.querySelector('iframe, input, canvas, svg') || ((el.innerText || '').trim().length >= 8)));
                    const hasCaptchaDom = Boolean(strictCap || genericCap);
                    const bodyText = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 4000) : '';
                    const url = location.href || '';
                    const title = document.title || '';
                    window.scrollTo(0, 0);
                    return JSON.stringify({heads, sortTabs, cheapestActive, hasCaptchaDom, remaining, bodyText, url, title});
                })()""",
                "returnByValue": True,
            },
            timeout=10.0,
        )
        raw_val = (ev_tr.get("result") or {}).get("value")
        if isinstance(raw_val, str) and raw_val.strip():
            obj = json.loads(raw_val)
            rem = list(obj.get("remaining") or [])
            stabs = list(obj.get("sortTabs") or [])
            has_cheap_tab = any(re.search(r"cheapest|lowest|低价|价格最低", str(t), re.IGNORECASE) for t in stabs)
            cheap_act = obj.get("cheapestActive")
            return {
                "heads": list(obj.get("heads") or []),
                "sort_tabs": stabs,
                "cheapest_active": cheap_act,
                "has_captcha_dom": bool(obj.get("hasCaptchaDom")),
                "reset_confirmed": (len(rem) == 0) and has_cheap_tab and (cheap_act is True),
                "remaining_active_filters": rem,
                "body_text": str(obj.get("bodyText") or ""),
                "url": str(obj.get("url") or ""),
                "title": str(obj.get("title") or ""),
            }
    except Exception as exc:
        return {"heads": [], "sort_tabs": [], "reset_confirmed": False, "remaining_active_filters": [], "body_text": "", "url": "", "title": "", "error": str(exc)}
    return {"heads": [], "sort_tabs": [], "reset_confirmed": False, "remaining_active_filters": [], "body_text": "", "url": "", "title": ""}


def index_base_itineraries(base_itineraries: list[dict[str, Any]] | None, airports: dict[str, Any] | None = None) -> dict[str, Any]:
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    by_exact: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = {}
    by_utc_5m: dict[tuple[str, str, int, int], list[tuple[float, float, dict[str, Any]]]] = {}
    by_url: dict[str, dict[str, Any]] = {}
    for it in base_itineraries or []:
        if not isinstance(it, dict):
            continue
        lgs = [lg for lg in (it.get("legs") or []) if isinstance(lg, dict)]
        # Index by outbound physical leg (legs[0]) so round-trip itineraries (PVG->MAD + MAD->PVG)
        # are indexed under PVG->MAD instead of collapsing to PVG->PVG.
        out_segs = list(lgs[0].get("segments") or []) if lgs else []
        if not out_segs:
            continue
        d_iata = str(out_segs[0].get("dep_iata") or "").strip().upper()
        a_iata = str(out_segs[-1].get("arr_iata") or "").strip().upper()
        d_loc = str(out_segs[0].get("dep_local") or "").strip()
        a_loc = str(out_segs[-1].get("arr_local") or "").strip()
        if d_iata and a_iata and len(d_loc) >= 16 and len(a_loc) >= 16:
            by_exact.setdefault((d_iata, a_iata, d_loc[:10], d_loc[11:16], a_loc[:10], a_loc[11:16]), []).append(it)
            try:
                d_tz = out_segs[0].get("dep_tz") or (ap_db.get(d_iata) or {}).get("tz")
                a_tz = out_segs[-1].get("arr_tz") or (ap_db.get(a_iata) or {}).get("tz")
                if d_tz and a_tz:
                    du_s = parse_dt_to_utc(d_loc, d_tz).timestamp()
                    au_s = parse_dt_to_utc(a_loc, a_tz).timestamp()
                    by_utc_5m.setdefault((d_iata, a_iata, int(du_s // 300), int(au_s // 300)), []).append((du_s, au_s, it))
            except Exception:
                pass
        tks = it.get("tickets") or []
        if tks and isinstance(tks[0], dict) and tks[0].get("booking_url"):
            by_url.setdefault(str(tks[0]["booking_url"]).strip(), it)
    return {"by_exact": by_exact, "by_utc_5m": by_utc_5m, "by_url": by_url}


def match_card_to_base(card: dict[str, Any], base_index: dict[str, Any], airports: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Match a parsed browser card to a UNIQUE compatible base itinerary (dep/arr/ret dates & return endpoints, <=300s UTC, stops, carrier, via_iatas, self-transfer)."""
    try:
        import search_engine as se

        _metro_groups = se._METRO_CITY_GROUPS
    except Exception:
        _metro_groups = ()

    def _same_iata_or_metro(a: str, b: str) -> bool:
        au, bu = a.strip().upper(), b.strip().upper()
        if not au or not bu:
            return False
        if au == bu:
            return True
        return any((au in members and bu in members) for _mn, members in _metro_groups)

    def _card_compatible(it_c: dict[str, Any]) -> bool:
        lgs_c = [lg for lg in (it_c.get("legs") or []) if isinstance(lg, dict)]
        leg0_segs = list(lgs_c[0].get("segments") or []) if lgs_c else []
        if not leg0_segs:
            return False
        c_ret = str(card.get("ret_date") or "").strip()[:10]
        if c_ret:
            if len(lgs_c) < 2:
                return False
            leg1_segs = list(lgs_c[1].get("segments") or [])
            if not leg1_segs:
                return False
            it_ret_date = str(leg1_segs[0].get("dep_local") or "").strip()[:10]
            if not it_ret_date or it_ret_date != c_ret:
                return False
            # P1-2: Verify RT return leg endpoints are compatible with queried route (e.g. PVG<->MAD must NOT match BCN->PVG!)
            ret_dep = str(leg1_segs[0].get("dep_iata") or "").strip().upper()
            ret_arr = str(leg1_segs[-1].get("arr_iata") or "").strip().upper()
            card_dep = str(card.get("dep_iata") or "").strip().upper()
            card_arr = str(card.get("arr_iata") or "").strip().upper()
            if not _same_iata_or_metro(ret_dep, card_arr) or not _same_iata_or_metro(ret_arr, card_dep):
                return False
        else:
            if len(lgs_c) >= 2:
                return False
        # P0-12: Separate-tickets / self-transfer cards MUST NEVER match a non-self-transfer SINGLE template!
        c_self = bool(card.get("self_transfer"))
        it_ps = str(it_c.get("purchase_structure") or "").strip().upper()
        it_self = (
            bool(it_c.get("self_transfer"))
            or it_ps.startswith("DIY")
            or any(bool(s.get("self_transfer") or s.get("self_transfer_after")) for s in leg0_segs)
        )
        if c_self and not it_self:
            return False
        if card.get("stops_unconfirmed"):
            return False
        c_stops = card.get("stops")
        if c_stops is not None and max(0, len(leg0_segs) - 1) != int(c_stops):
            return False
        c_car = str(card.get("carrier_code") or "").strip().upper()
        if c_car and c_car != "XX":
            it_cars: set[str] = set()
            for s in leg0_segs:
                al = re.sub(r"[^A-Z0-9]", "", str(s.get("airline") or "").upper())[:2]
                fn = re.sub(r"[^A-Z0-9]", "", str(s.get("operating_flight_no") or s.get("flight_no") or "").upper())[:2]
                if al:
                    it_cars.add(al)
                if fn:
                    it_cars.add(fn)
            if it_cars and c_car not in it_cars:
                return False
        c_vias = [str(v).strip().upper() for v in (card.get("via_iatas") or []) if len(str(v).strip()) == 3]
        if c_vias and len(leg0_segs) >= 2:
            it_vias = [str(s.get("arr_iata") or "").strip().upper() for s in leg0_segs[:-1]]
            if not all(v in it_vias for v in c_vias):
                return False
        return True

    by_exact = base_index.get("by_exact") or {}
    ek = (card["dep_iata"], card["arr_iata"], card["dep_date"], card["dep_hm"], card["arr_date"], card["arr_hm"])
    if ek in by_exact:
        exact_compat = [it_e for it_e in by_exact[ek] if _card_compatible(it_e)]
        if len(exact_compat) == 1:
            return exact_compat[0]
        if len(exact_compat) > 1:
            return None
    by_utc_5m = base_index.get("by_utc_5m") or {}
    if not by_utc_5m:
        return None
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    d_tz, a_tz = (ap_db.get(card["dep_iata"]) or {}).get("tz"), (ap_db.get(card["arr_iata"]) or {}).get("tz")
    if not d_tz or not a_tz:
        return None
    try:
        du_s = parse_dt_to_utc(f"{card['dep_date']}T{card['dep_hm']}:00", d_tz).timestamp()
        au_s = parse_dt_to_utc(f"{card['arr_date']}T{card['arr_hm']}:00", a_tz).timestamp()
        du_b, au_b = int(du_s // 300), int(au_s // 300)
    except Exception:
        return None
    hits: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for d_off in (0, -1, 1):
        for a_off in (0, -1, 1):
            for cand_du, cand_au, it_c in by_utc_5m.get((card["dep_iata"], card["arr_iata"], du_b + d_off, au_b + a_off)) or []:
                if id(it_c) in seen_ids:
                    continue
                if abs(du_s - cand_du) <= 300.0 and abs(au_s - cand_au) <= 300.0 and _card_compatible(it_c):
                    seen_ids.add(id(it_c))
                    hits.append(it_c)
    if len(hits) == 1:
        return hits[0]
    return None


def _infer_via_hubs_for_stops(dep_iata: str, arr_iata: str, stops: int, airline_txt: str, airports: dict[str, Any]) -> list[str]:
    low = (airline_txt or "").lower()
    if "ajet" in low and "china southern" in low:
        hub_cands = ["SAW", "BSZ"] if stops >= 2 else ["SAW"]
    elif "etihad" in low:
        hub_cands = ["AUH"]
    elif "air algerie" in low or "air algérie" in low:
        hub_cands = ["ALG"]
    elif "qatar" in low:
        hub_cands = ["DOH"]
    elif "emirates" in low:
        hub_cands = ["DXB"]
    elif "turkish" in low:
        hub_cands = ["IST"]
    elif "pegasus" in low or "ajet" in low:
        hub_cands = ["SAW"]
    elif "gulf air" in low:
        hub_cands = ["BAH"]
    elif "saudia" in low:
        hub_cands = ["RUH"]
    elif "egyptair" in low:
        hub_cands = ["CAI"]
    elif "finnair" in low:
        hub_cands = ["HEL"]
    elif "lufthansa" in low:
        hub_cands = ["FRA"]
    elif "air france" in low:
        hub_cands = ["CDG"]
    elif "klm" in low:
        hub_cands = ["AMS"]
    elif "british airways" in low or "virgin atlantic" in low:
        hub_cands = ["LHR", "DOH"]
    else:
        hub_cands = ["IST", "DOH", "FRA"]
    chosen = [h for h in hub_cands if h not in (dep_iata, arr_iata) and h in airports]
    for fb in ("IST", "DOH", "FRA", "DXB"):
        if len(chosen) >= stops:
            break
        if fb not in (dep_iata, arr_iata) and fb not in chosen:
            chosen.append(fb)
    return chosen[: max(1, stops)]


def build_browser_discovered_segments(card: dict[str, Any], airports: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Build chronological segments ONLY when real airports are explicitly observed (NEVER fabricates hubs when via_iatas is missing!)."""
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    dep_iata, arr_iata = str(card["dep_iata"]).upper(), str(card["arr_iata"]).upper()
    dep_tz = (ap_db.get(dep_iata) or {}).get("tz") or "UTC"
    arr_tz = (ap_db.get(arr_iata) or {}).get("tz") or "UTC"
    dep_loc, arr_loc = f"{card['dep_date']}T{card['dep_hm']}:00", f"{card['arr_date']}T{card['arr_hm']}:00"
    du, au = parse_dt_to_utc(dep_loc, dep_tz), parse_dt_to_utc(arr_loc, arr_tz)
    if au <= du:
        return []
    stops = max(0, int(card.get("stops") or 0))
    cc_code = str(card.get("carrier_code") or "XX").upper()
    eff_vias = [str(v).upper() for v in (card.get("via_iatas") or []) if str(v).upper() not in (dep_iata, arr_iata) and str(v).upper() in ap_db]
    if stops >= 1 and len(eff_vias) < stops:
        # Honest zero-fabrication rule (R2-P0-13): never invent IST/DOH/FRA hubs when card lacks observed transfer airports!
        return []
    if stops == 0:
        return [{
            "dep_iata": dep_iata, "arr_iata": arr_iata, "dep_local": dep_loc, "arr_local": arr_loc,
            "dep_tz": dep_tz, "arr_tz": arr_tz, "airline": cc_code,
            "operating_flight_no": f"{cc_code}_{dep_iata}{arr_iata}_{card['dep_hm'].replace(':', '')}",
        }]
    chain = [dep_iata] + eff_vias[:stops] + [arr_iata]
    n_hops = len(chain) - 1
    total_s = (au - du).total_seconds()
    wait_each_s = min(3 * 3600.0, max(1200.0, (total_s * 0.18) / max(1, n_hops - 1)))
    fly_total_s = max(1800.0, total_s - wait_each_s * (n_hops - 1))
    weights = [1.0 if i < n_hops - 1 else 2.4 for i in range(n_hops)]
    w_sum = sum(weights)
    segs_out: list[dict[str, Any]] = []
    cur_u = du
    is_self = bool(card.get("self_transfer"))
    for hi in range(n_hops):
        a_c, b_c = chain[hi], chain[hi + 1]
        a_tz, b_tz = (ap_db.get(a_c) or {}).get("tz") or dep_tz, (ap_db.get(b_c) or {}).get("tz") or arr_tz
        end_u = au if hi == n_hops - 1 else (cur_u + timedelta(seconds=fly_total_s * (weights[hi] / w_sum)))
        segs_out.append({
            "dep_iata": a_c, "arr_iata": b_c,
            "dep_local": cur_u.astimezone(ZoneInfo(a_tz)).strftime("%Y-%m-%dT%H:%M:00"),
            "arr_local": end_u.astimezone(ZoneInfo(b_tz)).strftime("%Y-%m-%dT%H:%M:00"),
            "dep_tz": a_tz, "arr_tz": b_tz,
            "airline": cc_code if cc_code != "XX" else "BR",
            "operating_flight_no": f"{cc_code}_{a_c}{b_c}_{hi+1}",
            "self_transfer": bool(is_self and hi > 0),
        })
        cur_u = end_u + timedelta(seconds=wait_each_s)
    return segs_out


def inspect_l3_checkout_text(
    text: str,
    *,
    base_price_cny: float = 0.0,
    page_currency: str = "",
) -> dict[str, Any]:
    """Parse L3 checkout text binding strictly to flight checkout/fare-summary context, explicit currency, standard adult & tax-inclusive total."""
    txt = text or ""
    _hc_neg_re = re.compile(
        r"\b(?:no|not(?:\s+a)?|without|non)[\s_-]+(?:hidden[\s_-]*city|throwaway\s*ticket|skip[\s_-]*lag)\b"
        r"|非甩尾|非弃程|不是甩尾|不是弃程|无弃程",
        re.IGNORECASE,
    )
    _st_neg_re = re.compile(
        r"\b(?:no|not(?:\s+a)?|without|non)[\s_-]+(?:self[\s_-]*transfer|baggage\s+re-?check)\b"
        r"|\bno\s+need\s+to\s+collect\s+and\s+re-?check\b|无需重新值机|无需重新托运|非自转",
        re.IGNORECASE,
    )
    txt_for_hc = _hc_neg_re.sub(" ", txt)
    txt_for_st = _st_neg_re.sub(" ", txt)
    hidden_city = bool(
        re.search(
            r"hidden[\s\-]*city|throwaway\s*ticket|skip[\s\-]*lag|finishes\s+in\s+[^,.\n]+.*?(?:layover|get\s+off)|甩尾|弃程",
            txt_for_hc,
            re.IGNORECASE | re.DOTALL,
        )
    )
    m_hd = re.search(r"finishes\s+in\s+([^,.\n]+)", txt_for_hc, re.IGNORECASE) if hidden_city else None
    hidden_dest = m_hd.group(1).strip()[:40] if m_hd else ""
    no_bag_strict = bool(re.search(r"can[’']t\s+bring\s+checked\s+or\s+cabin\s+baggage|no\s+checked\s+or\s+cabin\s+bag", txt, re.IGNORECASE))
    self_tx = bool(re.search(r"self[- ]transfer|collect\s+and\s+re-check|重新值机|重新托运", txt_for_st, re.IGNORECASE))

    sym_to_ccy = {
        "JP¥": "JPY", "JPY": "JPY", "CN¥": "CNY", "CNY": "CNY", "RMB": "CNY",
        "HK$": "HKD", "HKD": "HKD", "US$": "USD", "USD": "USD", "$": "USD",
        "CA$": "CAD", "CAD": "CAD", "AU$": "AUD", "AUD": "AUD", "S$": "SGD", "SGD": "SGD",
        "€": "EUR", "EUR": "EUR", "£": "GBP", "GBP": "GBP",
    }
    inferred_yen_ccy = detect_page_currency(txt, explicit_hint=page_currency) or "CNY"
    price_re = re.compile(
        r"(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|\b(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|SGD|AUD|CAD)(?![A-Za-z]))\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        re.IGNORECASE,
    )
    grand_total_re = re.compile(
        r"\b(?:locked\s+price|total\s+(?:price|due|amount|fare|to\s+pay)|grand\s+total|final\s+(?:price|total)|amount\s+due|pay\s+now|incl\.?\s*tax(?:es)?|including\s+tax(?:es)?|taxes?\s+included|flight\s+total)\b|"
        r"应付总价|含税总价|机票总价|订单总价|实付金额|总价|总计|合计",
        re.IGNORECASE,
    )
    # P0-5: Strictly unrestricted adult fare-family headings (NEVER match "1 adult passenger" / "Adult passenger details"!)
    adult_group_re = re.compile(
        r"\b(?:standard\s+adult|adult\s+economy|adult\s+fare|regular\s+adult|unrestricted\s+adult|"
        r"economy\s+(?:standard|classic|light|flex|basic|value))\b|成人标准|标准经济舱|成人票价|一般成人|普通成人",
        re.IGNORECASE,
    )
    excl_tax_re = re.compile(
        r"\b(?:excl\.?\s*tax(?:es)?|excluding\s+tax(?:es)?|before\s+tax(?:es)?|plus\s+tax(?:es)?|without\s+tax(?:es)?)\b|不含税|未含税|税前",
        re.IGNORECASE,
    )
    checkout_section_heading_re = re.compile(
        r"^(?:order\s+summary|flight\s+summary|fare\s+summary|price\s+summary|payment\s+summary|"
        r"your\s+flight(?:\s+summary)?|itinerary\s+summary|订单摘要|订单明细|费用明细|航班摘要|行程明细)[:：\s]*$",
        re.IGNORECASE,
    )
    lock_line_re = re.compile(
        r"locked\s+price\s+of\s*(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|\b(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|SGD|AUD|CAD)(?![A-Za-z]))\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        re.IGNORECASE,
    )
    lock_heading_re = re.compile(r"(?:locked\s+price(?:\s+of)?|price\s+locked\s+at)\s*:?", re.IGNORECASE)
    lock_heading_tax_paren_re = re.compile(
        r"\(\s*(?:(?:all\s+)?taxes?(?:\s*(?:&|and)\s*fees?)?\s*included|"
        r"incl\.?\s*taxes?(?:\s*(?:&|and)\s*fees?)?|含税)\s*\)",
        re.IGNORECASE,
    )
    base_fare_only_re = re.compile(
        r"\b(?:base\s+fare|fare\s+before\s+tax(?:es)?|net\s+fare|excl\.?\s*tax(?:es)?)\b|裸票价|不含税",
        re.IGNORECASE,
    )
    separate_tax_fee_re = re.compile(
        r"\b(?:taxes?(?:\s*(?:&|and)\s*fees?)?|airport\s+taxes?|carrier\s+surcharges?|fuel\s+surcharge|mandatory\s+fees?|booking\s+fee|service\s+fee|excl\.?\s*tax(?:es)?|plus\s+tax(?:es)?)\b|"
        r"税费|机建燃油|不含税|附加费",
        re.IGNORECASE,
    )
    incl_tax_re = re.compile(r"\b(?:incl\.?\s*tax(?:es)?|including\s+tax(?:es)?|taxes?\s+included|tax[\s-]*inclusive)\b|含税", re.IGNORECASE)
    non_flight_inline_only_re = re.compile(
        r"\b(?:add\s+a\s+hotel|book\s+a\s+hotel|hotel\s+add[\s-]*on|save\s+(?:up\s+to\s+)?\d+%\s+on\s+hotels?)\b|加订酒店|酒店加购",
        re.IGNORECASE,
    )
    # P0-6: Include Chinese non-flight promos (酒店套餐/租车/接送机/旅行保险); bare single-word 酒店/Hotels/租车/接送机 handled via lookahead so top-nav links never swallow checkout!
    non_flight_promo_re = re.compile(
        r"\b(?:hotel\s+(?:deals?|packages?|booking|offers?|stays?)|car\s+rental|airport\s+transfer|lounge\s+pass|travel\s+insurance|recommended\s+stays?|stay\s+deals?)\b|"
        r"酒店特惠|酒店套餐|酒店推荐|酒店优惠|酒店预订|租车优惠|租车套餐|租车服务|机场接送|接送机服务|接送机优惠|贵宾厅|旅行保险|旅行险|航意险",
        re.IGNORECASE,
    )
    standalone_nav_or_promo_re = re.compile(r"^(?:hotels?|酒店|租车|接送机)$", re.IGNORECASE)
    short_cn_promo_with_price_re = re.compile(r"酒店|租车|接送机")
    flight_context_re = re.compile(
        r"\b(?:flight\s+total|airfare|ticket\s+total|standard\s+adult|adult\s+economy|adult\s+fare)\b|机票总价|成人标准|成人票价",
        re.IGNORECASE,
    )
    # P0-6 & R2-P0-3: Exit non-flight promo blocks ONLY on blank lines or explicit flight/order/baggage headings (NEVER on bare "locked price" or "incl. taxes"!)
    checkout_reset_re = re.compile(
        r"\b(?:order\s+summary|flight\s+summary|fare\s+summary|price\s+(?:summary|details?)|payment\s+(?:summary|details?)|"
        r"your\s+flight|flight\s+details?|flight\s+total|airfare|ticket\s+total|standard\s+adult|adult\s+economy|adult\s+fare|"
        r"checked\s*(?:bag(?:gage)?|:)|carry[\s-]*on|baggage)\b|"
        r"(?-i:\b[A-Z]{3}\s*(?:->|→|<->|–|-)\s*[A-Z]{3}\b)|"
        r"(?-i:\b[A-Z]{2}\d{3,4}\b)|"
        r"机票总价|订单总价|订单摘要|订单明细|费用明细|航班信息|航班摘要|成人标准|成人票价|托运|行李",
        re.IGNORECASE,
    )
    restricted_neg_re = re.compile(
        r"\b(?:not(?:\s+a)?|no|non)[\s-]+(?:senior|elderly|student|youth|member[\s-]*only|staff|military)\b",
        re.IGNORECASE,
    )

    def _extract_prices_with_ccy(line_s: str) -> list[tuple[str, float]]:
        found: list[tuple[str, float]] = []
        for m in price_re.finditer(line_s):
            raw_sym = m.group(1)
            raw_u = raw_sym.upper()
            try:
                val = float(m.group(2).replace(",", ""))
            except Exception:
                continue
            if val <= 0.0:
                continue
            if raw_sym in ("¥", "￥"):
                ccy = inferred_yen_ccy if inferred_yen_ccy in ("JPY", "CNY") else "CNY"
            else:
                ccy = sym_to_ccy.get(raw_sym) or sym_to_ccy.get(raw_u) or ""
            if ccy and val <= _MAX_FARE_BY_CCY.get(ccy, 200000.0):
                found.append((ccy, val))
        return found

    restricted_excluded = False
    in_restricted_group = False
    restricted_seen_price = False
    in_non_flight_group = False
    non_flight_seen_price = False
    has_separate_unbundled_taxes = False
    pending_separate_tax = False
    pending_locked_price = False
    clean_lines: list[str] = []
    locked_cands: list[tuple[int, str, float]] = []
    grand_total_cands: list[tuple[int, str, float]] = []
    adult_base_cands: list[tuple[int, str, float]] = []
    # Preserve blank lines so completed priced blocks separated by a blank line reset cleanly
    raw_lines: list[str] = []
    for phys_ln in txt.splitlines():
        stripped_ln = phys_ln.strip()
        if not stripped_ln:
            raw_lines.append("")
        else:
            for part_ln in re.split(r"[|;；]+", stripped_ln):
                part_s = part_ln.strip()
                if part_s:
                    raw_lines.append(part_s)
    for idx_ln, ln in enumerate(raw_lines):
        if not ln:
            # R3-P0-4: Only exit restricted/non-flight blocks on a blank line AFTER the block has already seen a price;
            # NEVER clear pending_separate_tax on a blank line (e.g. "Taxes & fees\n\nCNY 279")!
            if in_restricted_group and restricted_seen_price:
                in_restricted_group = False
                restricted_seen_price = False
            if in_non_flight_group and non_flight_seen_price:
                in_non_flight_group = False
                non_flight_seen_price = False
            continue
        ln_prices = _extract_prices_with_ccy(ln)
        ln_for_restr = restricted_neg_re.sub(" ", ln)
        if _RESTRICTED_FARE_RE.search(ln_for_restr) or _STUDENT_RESTRICTED_RE.search(ln_for_restr):
            # R2-P0-2: Always enter restricted state (even when restricted line carries its own price, e.g. "Student only CNY 199\nTaxes & fees CNY 50\nGrand Total: CNY 249")
            in_non_flight_group = False
            non_flight_seen_price = False
            pending_separate_tax = False
            pending_locked_price = False
            in_restricted_group = True
            restricted_seen_price = bool(ln_prices)
            if ln_prices:
                restricted_excluded = True
            continue
        if in_restricted_group:
            if adult_group_re.search(ln) or checkout_section_heading_re.fullmatch(ln):
                in_restricted_group = False
                restricted_seen_price = False
            else:
                if ln_prices:
                    restricted_excluded = True
                    restricted_seen_price = True
                continue
        if standalone_nav_or_promo_re.fullmatch(ln):
            # P0-6 + #13: Distinguish top-nav "Hotels"/"酒店"/"租车" (next line has no price, e.g. "Trains"/"火车票") from promo block ("酒店\n总价 CNY 1699")!
            next_ln = raw_lines[idx_ln + 1] if (idx_ln + 1 < len(raw_lines)) else ""
            if next_ln and _extract_prices_with_ccy(next_ln) and not flight_context_re.search(next_ln):
                in_non_flight_group = True
                non_flight_seen_price = False
                pending_locked_price = False
            continue
        if non_flight_inline_only_re.search(ln) and not flight_context_re.search(ln):
            # Single-line upsell banner (e.g. "Add a hotel to save 15%"): skip ONLY this line!
            continue
        if ln_prices and short_cn_promo_with_price_re.search(ln) and not flight_context_re.search(ln):
            # Single-line Chinese non-flight add-on price (e.g. "租车 CNY 399", "接送机 CNY 199"): skip ONLY this line!
            continue
        if non_flight_promo_re.search(ln) and not flight_context_re.search(ln):
            # If the add-on/promo line already carries its own price (e.g. "Travel insurance CNY 80", "Hotel deals Total price USD 129"),
            # skip ONLY this line so subsequent Order summary / Grand Total / Baggage lines are preserved!
            if not ln_prices:
                in_non_flight_group = True
                non_flight_seen_price = False
                pending_locked_price = False
            continue
        if in_non_flight_group:
            # R2-P0-3: Stay inside non-flight promo block across multiple priced lines (e.g. "CNY 1000 per night\nGrand total CNY 2000")
            # until a blank line (after seeing a price) or explicit flight/order/baggage heading!
            if checkout_reset_re.search(ln) or adult_group_re.search(ln):
                in_non_flight_group = False
                non_flight_seen_price = False
            else:
                if ln_prices:
                    non_flight_seen_price = True
                continue
        # P0-4 & R2-P0-4: Explicit excl. taxes beats generic "total price" / "locked price";
        # standalone next-line "(excl. taxes)" retroactively invalidates candidates added on idx_ln - 1!
        if excl_tax_re.search(ln):
            has_separate_unbundled_taxes = True
            pending_separate_tax = False
            pending_locked_price = False
            if not ln_prices and idx_ln > 0:
                prev_idx = idx_ln - 1
                locked_cands = [c for c in locked_cands if c[0] != prev_idx]
                grand_total_cands = [c for c in grand_total_cands if c[0] != prev_idx]
                adult_base_cands = [c for c in adult_base_cands if c[0] != prev_idx]
            continue
        clean_lines.append(ln)
        # P0-4: Multi-line separate taxes (e.g. "Taxes & fees\nCNY 279" or "Taxes & fees\n\nCNY 279")
        if pending_separate_tax:
            pending_separate_tax = False
            if ln_prices and not grand_total_re.search(ln) and not incl_tax_re.search(ln):
                has_separate_unbundled_taxes = True
                continue
        if separate_tax_fee_re.search(ln) and not incl_tax_re.search(ln):
            pending_locked_price = False
            if ln_prices:
                has_separate_unbundled_taxes = True
            else:
                pending_separate_tax = True
            continue
        if base_fare_only_re.search(ln) and not grand_total_re.search(ln):
            pending_locked_price = False
            continue
        # R3-P0-3 & R4-P0-3: Cross-line "Locked price of\nCNY 600" binding ONLY for explicit heading + standalone amount line!
        if pending_locked_price:
            pending_locked_price = False
            if ln_prices:
                rem_lk = price_re.sub("", ln)
                rem_lk = incl_tax_re.sub("", rem_lk)
                rem_lk = re.sub(r"[\s()（）\[\]:：·•\-–—,/]+", "", rem_lk)
                if not rem_lk:
                    locked_cands.append((idx_ln, ln_prices[0][0], ln_prices[0][1]))
        m_lock_ln = lock_line_re.search(ln)
        if m_lock_ln:
            raw_s = m_lock_ln.group(1)
            lk_ccy = (inferred_yen_ccy if inferred_yen_ccy in ("JPY", "CNY") else "CNY") if raw_s in ("¥", "￥") else (sym_to_ccy.get(raw_s) or sym_to_ccy.get(raw_s.upper()) or "CNY")
            try:
                lk_val = float(m_lock_ln.group(2).replace(",", ""))
            except Exception:
                lk_val = 0.0
            if lk_ccy and 0.0 < lk_val <= _MAX_FARE_BY_CCY.get(lk_ccy, 200000.0):
                locked_cands.append((idx_ln, lk_ccy, lk_val))
        elif not ln_prices:
            ln_for_lock_heading = re.sub(r"\s+", " ", lock_heading_tax_paren_re.sub(" ", ln)).strip()
            if lock_heading_re.fullmatch(ln_for_lock_heading):
                pending_locked_price = True
        if ln_prices:
            if grand_total_re.search(ln):
                for p_ccy, p_val in ln_prices:
                    grand_total_cands.append((idx_ln, p_ccy, p_val))
            elif adult_group_re.search(ln):
                for p_ccy, p_val in ln_prices:
                    adult_base_cands.append((idx_ln, p_ccy, p_val))
    clean_txt = "\n".join(clean_lines)

    l3_ccy: str | None = None
    l3_val: float | None = None
    if locked_cands:
        _, l3_ccy, l3_val = locked_cands[0]
    elif grand_total_cands:
        # Tax-inclusive grand total strictly takes priority over base adult fare (never pick cheaper base fare over tax-inclusive total!)
        gt_pairs = [(c[1], c[2]) for c in grand_total_cands]
        cny_gt = [p for p in gt_pairs if p[0] == "CNY"]
        pool_gt = cny_gt if cny_gt else gt_pairs
        l3_ccy, l3_val = max(pool_gt, key=lambda kv: kv[1])
    elif adult_base_cands and not has_separate_unbundled_taxes:
        ab_pairs = [(c[1], c[2]) for c in adult_base_cands]
        cny_ab = [p for p in ab_pairs if p[0] == "CNY"]
        pool_ab = cny_ab if cny_ab else ab_pairs
        if base_price_cny > 0 and all(p[0] == "CNY" for p in pool_ab):
            near = [p for p in pool_ab if abs(p[1] - base_price_cny) / base_price_cny <= 0.45]
            l3_ccy, l3_val = min(near, key=lambda kv: abs(kv[1] - base_price_cny)) if near else min(pool_ab, key=lambda kv: kv[1])
        else:
            l3_ccy, l3_val = min(pool_ab, key=lambda kv: kv[1])

    bag_explicit: bool | None = None
    bag_pieces = 0
    bag_summary_l3 = ""
    if hidden_city or no_bag_strict:
        bag_explicit = False
    elif re.search(
        r"\bchecked\b(?:\s*[:\-]|\s+(?:bag(?:gage)?|luggage|allowance|\d+\s*(?:x|×|pc|piece|kg)))"
        r"|\bhold\s+bag|\d+\s*[x×]\s*\d+\s*kg\s*(?:checked|hold|托运)|免费托运|托运行李",
        clean_txt,
        re.IGNORECASE,
    ):
        from ranking_engine import ticket_has_checked_baggage

        bag_lns = [l for l in clean_lines if re.search(r"checked|hold|bag(?:gage)?|luggage|托运|行李", l, re.IGNORECASE)]
        if bag_lns:
            bag_summary_l3 = " | ".join(bag_lns)
            bag_explicit = bool(ticket_has_checked_baggage({"baggage_summary": bag_summary_l3}))
            if bag_explicit:
                m_pcs = re.search(r"\b([1-9])\s*(?:[x×]\s*\d+\s*kg|pcs?|pieces?|checked\s+bags?|件(?:免费)?托运)", bag_summary_l3, re.IGNORECASE)
                bag_pieces = int(m_pcs.group(1)) if m_pcs else 1

    return {
        "hidden_city": hidden_city, "hidden_city_final_dest": hidden_dest,
        "no_cabin_or_checked_bag": no_bag_strict, "self_transfer_recheck": self_tx,
        "restricted_fare_excluded": restricted_excluded,
        "l3_currency": l3_ccy,
        "l3_price_orig": l3_val,
        "l3_price_cny": l3_val if (l3_val is not None and l3_ccy == "CNY") else None,
        "l3_checked_bag_explicit": bag_explicit,
        "l3_checked_bag_pieces": bag_pieces,
        "l3_baggage_summary": bag_summary_l3[:180],
    }


def propagate_hidden_city_to_siblings(
    itineraries: list[dict[str, Any]],
    confirmed_hc_flights: set[tuple[str, str]],
    *,
    final_dest_by_flight: dict[tuple[str, str], str] | None = None,
    exclude_itinerary_ids: set[str] | None = None,
    clone: bool = False,
) -> list[dict[str, Any]]:
    """Propagate confirmed Kiwi hidden-city flights strictly per-ticket (NEVER mutating unrelated/non-Kiwi sibling tickets)."""
    if not confirmed_hc_flights:
        return []
    from ranking_engine import assign_segments_to_tickets

    dest_map = final_dest_by_flight or {}
    excl_ids = {str(x) for x in (exclude_itinerary_ids or set()) if x}
    updated_siblings: list[dict[str, Any]] = []
    for raw_it in itineraries or []:
        if not isinstance(raw_it, dict):
            continue
        it_id = str(raw_it.get("itinerary_id") or "")
        if it_id and it_id in excl_ids:
            continue
        raw_tks = [t for t in (raw_it.get("tickets") or []) if isinstance(t, dict)]
        if not raw_tks:
            continue
        legs_it = [lg for lg in (raw_it.get("legs") or []) if isinstance(lg, dict)]
        segs = [s for leg in legs_it for s in (leg.get("segments") or [])]
        if not segs:
            continue

        try:
            tk_seg_map, is_tk_auth = assign_segments_to_tickets(legs_it, raw_tks, return_authoritative=True)
            if not is_tk_auth and len(raw_tks) > 1:
                tk_seg_map = []
        except Exception:
            tk_seg_map = []

        matched_tk_hits: dict[int, tuple[str, str]] = {}
        for tk_idx, tk in enumerate(raw_tks):
            if "kiwi" not in str(tk.get("seller") or "").lower():
                continue
            owned_idxs = (
                tk_seg_map[tk_idx]
                if (tk_seg_map and tk_idx < len(tk_seg_map) and tk_seg_map[tk_idx])
                else (list(range(len(segs))) if len(raw_tks) == 1 else [])
            )
            for s_i in owned_idxs:
                if 0 <= s_i < len(segs):
                    s = segs[s_i]
                    k_s = (
                        re.sub(r"[^A-Z0-9]", "", str(s.get("operating_flight_no") or s.get("flight_no") or "").upper()),
                        str(s.get("dep_local") or "")[:10],
                    )
                    if k_s in confirmed_hc_flights:
                        matched_tk_hits[tk_idx] = k_s
                        break

        if not matched_tk_hits:
            continue

        it = json.loads(json.dumps(raw_it, ensure_ascii=False)) if clone else raw_it
        it["hidden_city"] = True
        tks_out = it.get("tickets") or []
        for tk_idx, hit_key in matched_tk_hits.items():
            if 0 <= tk_idx < len(tks_out) and isinstance(tks_out[tk_idx], dict):
                tk = tks_out[tk_idx]
                dest_n = f"->{dest_map[hit_key]}" if dest_map.get(hit_key) else ""
                hc_prefix = f"⚠甩尾弃程票(Hidden-City{dest_n}·严禁托运行李/仅限随身个人小包)"
                tk["hidden_city"] = True
                tk["checked_bag_included"] = False
                tk["checked_baggage_included"] = False
                if tk.get("requested_baggage_included") is True:
                    tk["requested_baggage_included"] = False
                old_b = str(tk.get("baggage_summary") or "").strip()
                if "甩尾" not in old_b and "hidden-city" not in old_b.lower():
                    tk["baggage_summary"] = f"{hc_prefix}；{old_b}" if old_b else hc_prefix
        updated_siblings.append(it)
    return updated_siblings


def _norm_src_token(s: str) -> str:
    return str(s or "").strip().lower().replace("-", "_").replace(".", "_").replace(" ", "_")


def _infer_route_hub_and_dir(
    route: str,
    plan_q: dict[str, Any] | None = None,
    *,
    leg_hint: str = "",
    url: str = "",
    explicit_direction_side: str = "",
) -> tuple[str, str, list[str]]:
    """Infer (hub, direction_side, anchor_iatas) respecting explicit direction_side & metro-aware reverse detection."""
    parts = [p.strip().upper() for p in re.split(r"<->|->|→|⇄", str(route or "")) if p.strip()]
    if len(parts) < 2 and url:
        m_dc = re.search(r"[?&]dcity=([a-z]{3})\b", str(url), re.IGNORECASE)
        m_ac = re.search(r"[?&]acity=([a-z]{3})\b", str(url), re.IGNORECASE)
        if m_dc and m_ac:
            parts = [m_dc.group(1).upper(), m_ac.group(1).upper()]
    pq = plan_q if isinstance(plan_q, dict) else {}
    base_origs = [str(x).strip().upper() for x in (pq.get("base_origins") or pq.get("origins") or []) if len(str(x).strip()) == 3]
    base_dests = [str(x).strip().upper() for x in (pq.get("base_destinations") or pq.get("destinations") or []) if len(str(x).strip()) == 3]
    orig_set, dest_set = set(base_origs), set(base_dests)

    lh_u = str(leg_hint or "").strip().upper()
    is_return_leg = lh_u in ("RETURN", "INBOUND", "INBOUND_ONE_WAY", "RET", "BACK")

    exp_dir = str(explicit_direction_side or "").strip().lower()
    if exp_dir in ("origins", "destinations"):
        if exp_dir == "origins":
            hub = parts[0][:3] if parts and len(parts[0]) == 3 else ""
            anc = base_origs if is_return_leg else base_dests
            if not anc and len(parts) >= 2 and len(parts[-1]) == 3:
                anc = [parts[-1]]
            return hub, "origins", anc
        hub = parts[-1][:3] if len(parts) >= 2 and len(parts[-1]) == 3 else ""
        anc = base_dests if is_return_leg else base_origs
        if not anc and parts and len(parts[0]) == 3:
            anc = [parts[0]]
        return hub, "destinations", anc

    # Respect explicit boolean is_reverse_region (NEVER flip explicit False like PVG,SHA -> MAD!)
    if isinstance(pq.get("is_reverse_region"), bool):
        is_rev = bool(pq["is_reverse_region"])
    elif base_origs and base_dests:
        try:
            import search_engine as se

            is_rev = bool(se._is_reverse_regional_pool(base_origs, base_dests))
        except Exception:
            is_rev = len(base_origs) > len(base_dests) and len(base_dests) <= 1 and len(base_origs) > 2
    else:
        is_rev = False

    if not is_return_leg and len(parts) >= 2 and len(parts[0]) == 3 and len(parts[-1]) == 3:
        if (not is_rev) and orig_set and (parts[-1] in orig_set) and (parts[0] not in orig_set):
            is_return_leg = True
        elif is_rev and dest_set and (parts[0] in dest_set) and (parts[-1] not in dest_set):
            is_return_leg = True

    eff_hub_on_origin_side = (not is_rev and is_return_leg) or (is_rev and not is_return_leg)
    if eff_hub_on_origin_side:
        hub = parts[0][:3] if parts and len(parts[0]) == 3 else ""
        anc = base_origs if is_return_leg else base_dests
        if not anc and len(parts) >= 2 and len(parts[-1]) == 3:
            anc = [parts[-1]]
        return hub, "origins", anc
    hub = parts[-1][:3] if len(parts) >= 2 and len(parts[-1]) == 3 else ""
    anc = base_dests if is_return_leg else base_origs
    if not anc and parts and len(parts[0]) == 3:
        anc = [parts[0]]
    return hub, "destinations", anc


def _expand_iso_date_range(start_s: str, end_s: str = "") -> list[str]:
    s0 = str(start_s or "").strip()[:10]
    s1 = str(end_s or "").strip()[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s0):
        return []
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s1) or s1 < s0:
        return [s0]
    try:
        d0, d1 = date.fromisoformat(s0), date.fromisoformat(s1)
        out_ds: list[str] = []
        cur = d0
        while cur <= d1 and len(out_ds) < 90:
            out_ds.append(cur.isoformat())
            cur += timedelta(days=1)
        return out_ds
    except Exception:
        return [s0]


def _extract_plan_date_window(plan: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Extract sorted (departure_dates, return_dates) across hybrid, browser_only, and shortlist plans."""
    dep_dates: list[str] = []
    ret_dates: list[str] = []
    mdf = plan.get("multi_day_fallback_rule") if isinstance(plan.get("multi_day_fallback_rule"), dict) else {}
    pq = plan.get("query") if isinstance(plan.get("query"), dict) else {}

    for src_list, dst_list in (
        (mdf.get("departure_dates") or plan.get("departure_dates") or [], dep_dates),
        (mdf.get("return_dates") or plan.get("return_dates") or [], ret_dates),
    ):
        for x in src_list:
            xs = str(x or "").strip()[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", xs) and xs not in dst_list:
                dst_list.append(xs)

    if not dep_dates:
        dep_dates = _expand_iso_date_range(str(pq.get("departure_date") or ""), str(pq.get("departure_date_end") or ""))
    if not dep_dates:
        dw = str(plan.get("departure_window") or pq.get("departure_window") or "").strip()
        m_dw = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:\.\.|to|~|–|-)\s*(\d{4}-\d{2}-\d{2})", dw)
        if m_dw:
            dep_dates = _expand_iso_date_range(m_dw.group(1), m_dw.group(2))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", dw[:10]):
            dep_dates = [dw[:10]]

    if not ret_dates:
        ret_dates = _expand_iso_date_range(str(pq.get("return_date") or ""), str(pq.get("return_date_end") or ""))
    if not ret_dates:
        rw = str(plan.get("return_window") or pq.get("return_window") or "").strip()
        m_rw = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:\.\.|to|~|–|-)\s*(\d{4}-\d{2}-\d{2})", rw)
        if m_rw:
            ret_dates = _expand_iso_date_range(m_rw.group(1), m_rw.group(2))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", rw[:10]):
            ret_dates = [rw[:10]]

    return sorted(set(dep_dates)), sorted(set(ret_dates))


def _valid_date_pairs(dep_dates: list[str], ret_dates: list[str]) -> list[tuple[str, str]]:
    if ret_dates:
        return [(d, r) for d in dep_dates for r in ret_dates if r >= d]
    return [(d, "") for d in dep_dates]


def _replace_trip_url_dates(base_url: str, dep_d: str, ret_d: str = "") -> str:
    """Rewrite ddate / rdate / triptype query parameters on a Trip.com search URL without losing other parameters."""
    u = str(base_url or "").strip()
    if not u or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_d[:10]):
        return u
    try:
        sp = urllib.parse.urlsplit(u)
        qsl = urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
        out_q: list[tuple[str, str]] = []
        seen_d = seen_r = seen_tt = False
        has_ret = bool(ret_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ret_d[:10]))
        for k, v in qsl:
            kl = k.lower()
            if kl == "ddate":
                out_q.append((k, dep_d[:10]))
                seen_d = True
            elif kl == "rdate":
                if has_ret:
                    out_q.append((k, ret_d[:10]))
                    seen_r = True
            elif kl == "triptype":
                out_q.append((k, "rt" if has_ret else "ow"))
                seen_tt = True
            else:
                out_q.append((k, v))
        if not seen_d:
            out_q.append(("ddate", dep_d[:10]))
        if not seen_tt and qsl:
            out_q.append(("triptype", "rt" if has_ret else "ow"))
        if has_ret and not seen_r:
            out_q.append(("rdate", ret_d[:10]))
        return urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path, urllib.parse.urlencode(out_q), sp.fragment))
    except Exception:
        return u


def _url_has_currency_param(url: str) -> str | None:
    m = re.search(r"[?&](?:curr|currency)=([A-Za-z]{3})\b", str(url or ""), re.IGNORECASE)
    return m.group(1).upper() if m else None


def collect_plan_tasks(
    plan: dict[str, Any],
    *,
    scope: str = "targets",
    max_items: int = 160,
    sources: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build an ordered, deduplicated list of concrete per-date browser verification tasks (Post-GF Trip.com ordering)."""
    seen_urls: set[str] = set()
    norm_scope = (scope or "targets").strip().lower()
    norm_srcs = {_norm_src_token(s) for s in (sources or []) if str(s or "").strip()}
    plan_q = plan.get("query") if isinstance(plan.get("query"), dict) else {}
    plan_dep_dates, plan_ret_dates = _extract_plan_date_window(plan)
    plan_date_pairs = _valid_date_pairs(plan_dep_dates, plan_ret_dates)
    target_gf: list[dict[str, Any]] = []
    target_tr: list[dict[str, Any]] = []
    batch_gf: list[dict[str, Any]] = []
    wave_tr: list[dict[str, Any]] = []

    def _split_date_spec(raw_dt: str, url_s: str = "") -> tuple[str, str]:
        s = str(raw_dt or "").strip()
        dd_u = rd_u = ""
        m_dd = re.search(r"[?&](?:ddate|date)=(\d{4}-\d{2}-\d{2})\b", url_s or "")
        m_rd = re.search(r"[?&]rdate=(\d{4}-\d{2}-\d{2})\b", url_s or "")
        if m_dd:
            dd_u = m_dd.group(1)
        if m_rd:
            rd_u = m_rd.group(1)
        if ".." in s:
            p0, p1 = [x.strip() for x in s.split("..", 1)]
            d0 = p0[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p0[:10]) else dd_u
            r0 = p1[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p1[:10]) else rd_u
            if d0:
                return d0, r0
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return s, rd_u
        if dd_u:
            return dd_u, rd_u
        return "", rd_u

    def _push(bucket: list[dict[str, Any]], item: dict[str, Any]) -> None:
        if norm_srcs and _norm_src_token(str(item.get("source") or "")) not in norm_srcs:
            return
        u = str(item.get("url") or "").strip()
        if u and u not in seen_urls:
            seen_urls.add(u)
            fb_u = str(item.get("url_fallback") or "").strip()
            if not fb_u or fb_u == u or not _url_has_currency_param(u):
                item["url_fallback"] = None
            dd = str(item.get("dep_date") or "").strip()
            rd = str(item.get("ret_date") or "").strip()
            dd2, rd2 = _split_date_spec(str(item.get("date") or ""), u)
            if not dd:
                dd = dd2
            if not rd:
                rd = rd2
            item["dep_date"] = dd
            item["ret_date"] = rd
            route_s = str(item.get("route") or "")
            kind_u = str(item.get("kind") or "").upper()
            is_rt_hint = bool(rd) or ("<->" in route_s) or (kind_u == "ROUND_TRIP")
            item["trip_type"] = "ROUND_TRIP" if is_rt_hint else "ONE_WAY"
            if dd:
                item["date"] = f"{dd}..{rd}" if rd else (str(item.get("date") or "").strip() or dd)
            bucket.append(item)

    if norm_scope in ("targets", "all"):
        for tgt in plan.get("cross_verify_targets") or []:
            it_id = str(tgt.get("itinerary_id") or "")
            flights = list(tgt.get("flights") or [])
            sub_urls = tgt.get("exact_date_urls") or ([tgt] if (tgt.get("google_flights_url") or tgt.get("trip_com_url")) else [])
            for leg_u in sub_urls:
                gf_u = str(leg_u.get("google_flights_url") or "").strip()
                gf_fb = str(leg_u.get("google_flights_url_fallback") or "").strip()
                tr_u = str(leg_u.get("trip_com_url") or "").strip()
                route = str(leg_u.get("route") or tgt.get("route") or "")
                leg_hint = str(leg_u.get("leg") or leg_u.get("direction") or tgt.get("leg") or "")
                dt_raw = str(leg_u.get("date") or leg_u.get("dep_date") or tgt.get("dep_date") or "").strip()
                ret_raw = str(leg_u.get("return_date") or leg_u.get("ret_date") or tgt.get("return_date") or "").strip()
                exp_dir_u = str(leg_u.get("direction_side") or tgt.get("direction_side") or "")
                h_inf, d_side, anc_i = _infer_route_hub_and_dir(
                    route, plan_q, leg_hint=leg_hint, url=tr_u or gf_u, explicit_direction_side=exp_dir_u
                )
                if gf_u:
                    dd_gf, rd_gf = _split_date_spec(dt_raw, gf_u)
                    eff_rd_gf = ret_raw[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ret_raw[:10]) else rd_gf
                    if not eff_rd_gf and tr_u:
                        _, rd_from_tr = _split_date_spec("", tr_u)
                        eff_rd_gf = rd_from_tr
                    dt_disp_gf = f"{dd_gf}..{eff_rd_gf}" if (dd_gf and eff_rd_gf) else (dt_raw or dd_gf)
                    _push(target_gf, {
                        "kind": "GOOGLE_FLIGHTS_TARGET", "source": "Google Flights", "itinerary_id": it_id,
                        "flights": flights, "hub": h_inf, "direction_side": d_side, "anchor_iatas": anc_i,
                        "route": route, "date": dt_disp_gf, "dep_date": dd_gf, "ret_date": eff_rd_gf,
                        "url": gf_u, "url_fallback": gf_fb or None,
                    })
                if tr_u:
                    dd_tr, rd_tr = _split_date_spec(dt_raw, tr_u)
                    eff_rd_tr = ret_raw[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ret_raw[:10]) else rd_tr
                    dt_disp_tr = f"{dd_tr}..{eff_rd_tr}" if (dd_tr and eff_rd_tr) else (dt_raw or dd_tr)
                    _push(target_tr, {
                        "kind": "TRIP_COM_TARGET", "source": "Trip.com", "itinerary_id": it_id, "flights": flights,
                        "hub": h_inf, "direction_side": d_side, "anchor_iatas": anc_i, "leg": leg_hint,
                        "route": route, "date": dt_disp_tr, "dep_date": dd_tr, "ret_date": eff_rd_tr,
                        "url": tr_u, "url_fallback": None,
                    })

    if norm_scope in ("batches", "all"):
        for b_idx, b in enumerate(plan.get("google_flights_batches") or [], 1):
            bno = b.get("batch_no", b_idx)
            origins = [str(o).strip().upper() for o in (b.get("origins") or []) if str(o).strip()]
            destinations = [str(d).strip().upper() for d in (b.get("destinations") or []) if str(d).strip()]
            dest_q = str(b.get("destination_query") or "")
            dir_side = str(b.get("direction_side") or ("destinations" if destinations and not (len(origins) >= 2 and not destinations) else "origins"))
            gf_o_toks = list(b.get("gf_origin_tokens") or origins)
            gf_d_toks = list(b.get("gf_dest_tokens") or (destinations if destinations else ([dest_q] if dest_q else [])))
            fb_default = str(b.get("google_flights_url_fallback") or "").strip()
            cabin_b = str(b.get("cabin") or plan_q.get("cabin") or "ECONOMY")
            adults_b = int(b.get("adults") or plan_q.get("adults") or 1)
            by_d = b.get("google_flights_urls_by_date")
            by_d_fb = b.get("google_flights_urls_by_date_fallback") if isinstance(b.get("google_flights_urls_by_date_fallback"), dict) else {}
            b_ret_dates_hint = [str(r).strip()[:10] for r in (b.get("return_dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r).strip()[:10])]
            b_single_ret_hint = b_ret_dates_hint[0] if len(b_ret_dates_hint) == 1 else str(b.get("best_return_date") or (plan_q.get("return_date") if not plan_q.get("return_date_end") else "") or "").strip()[:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", b_single_ret_hint):
                b_single_ret_hint = ""
            expanded_entries: list[tuple[str, str, str, str, str]] = []  # (dt_disp, dep_d, ret_d, url, fb)
            if isinstance(by_d, dict) and by_d:
                for dk, du in by_d.items():
                    du_s = str(du or "").strip()
                    if not du_s:
                        continue
                    dd, rd = _split_date_spec(str(dk), du_s)
                    eff_rd = rd or b_single_ret_hint
                    disp_dk = f"{dd}..{eff_rd}" if (dd and eff_rd and ".." not in str(dk)) else str(dk).strip()
                    fb_dk = str(by_d_fb.get(dk) or "").strip()
                    if not _url_has_currency_param(du_s):
                        fb_dk = ""
                    elif not fb_dk and dd and gf_o_toks and gf_d_toks:
                        try:
                            import search_engine as se

                            o_a = gf_o_toks if len(gf_o_toks) > 1 else gf_o_toks[0]
                            d_a = gf_d_toks if len(gf_d_toks) > 1 else gf_d_toks[0]
                            lgs_fb = [{"origin": o_a, "destination": d_a, "date": dd}]
                            if eff_rd:
                                lgs_fb.append({"origin": d_a, "destination": o_a, "date": eff_rd})
                            fb_dk = se.build_google_flights_url(
                                lgs_fb, cabin=cabin_b, adults=adults_b, currency=None, tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                        except Exception:
                            fb_dk = ""
                    expanded_entries.append((disp_dk, dd, eff_rd, du_s, fb_dk))
            elif isinstance(by_d, list) and by_d:
                for ent in by_d:
                    if not isinstance(ent, dict) or not str(ent.get("url") or "").strip():
                        continue
                    du_s = str(ent["url"]).strip()
                    dk_s = str(ent.get("date") or ent.get("depart_date") or "").strip()
                    rd_s = str(ent.get("return_date") or ent.get("ret_date") or "").strip()
                    dd, rd2 = _split_date_spec(dk_s, du_s)
                    eff_rd = rd_s[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rd_s[:10]) else rd2
                    disp_s = f"{dd}..{eff_rd}" if (dd and eff_rd) else (dk_s or dd)
                    fb_ent = str(ent.get("url_fallback") or "").strip() if _url_has_currency_param(du_s) else ""
                    expanded_entries.append((disp_s, dd, eff_rd, du_s, fb_ent))

            # R2-P0-11 & P0-5: Long multi-day OW / RT windows expand into concrete per-date/per-pair URLs with date-matched fallbacks (NEVER inherit day-1 fallback!)
            if not expanded_entries:
                dates_l = [str(d).strip()[:10] for d in (b.get("dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d).strip()[:10])]
                if not dates_l:
                    dates_l = list(plan_dep_dates)
                if not dates_l:
                    bd = str(b.get("best_date") or plan_q.get("departure_date") or "").strip()[:10]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bd):
                        dates_l = [bd]
                ret_dates_l = [str(r).strip()[:10] for r in (b.get("return_dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r).strip()[:10])]
                if not ret_dates_l:
                    ret_dates_l = list(plan_ret_dates)
                if not ret_dates_l:
                    br = str(b.get("best_return_date") or plan_q.get("return_date") or "").strip()[:10]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", br):
                        ret_dates_l = [br]
                base_u = str(b.get("google_flights_url") or "").strip()
                base_curr = _url_has_currency_param(base_u)
                best_d_b = str(b.get("best_date") or (dates_l[0] if dates_l else "")).strip()[:10]
                best_r_b = str(b.get("best_return_date") or (ret_dates_l[0] if ret_dates_l else "")).strip()[:10]

                if (len(dates_l) > 1 or len(ret_dates_l) > 1) and gf_o_toks and gf_d_toks:
                    import search_engine as se

                    orig_arg = gf_o_toks if len(gf_o_toks) > 1 else gf_o_toks[0]
                    dest_arg = gf_d_toks if len(gf_d_toks) > 1 else gf_d_toks[0]
                    pairs_to_gen = _valid_date_pairs(dates_l, ret_dates_l)
                    for d_i, r_i in pairs_to_gen:
                        if base_u and d_i == best_d_b and r_i == best_r_b:
                            u_gen = base_u
                            fb_gen = (fb_default if (base_curr and fb_default and fb_default != base_u and not _url_has_currency_param(fb_default)) else "")
                            if base_curr and not fb_gen:
                                legs_g0 = [{"origin": orig_arg, "destination": dest_arg, "date": d_i}]
                                if r_i:
                                    legs_g0.append({"origin": dest_arg, "destination": orig_arg, "date": r_i})
                                fb_gen = se.build_google_flights_url(
                                    legs_g0, cabin=cabin_b, adults=adults_b, currency=None, tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                                )
                        else:
                            legs_g = [{"origin": orig_arg, "destination": dest_arg, "date": d_i}]
                            if r_i:
                                legs_g.append({"origin": dest_arg, "destination": orig_arg, "date": r_i})
                            u_gen = se.build_google_flights_url(
                                legs_g, cabin=cabin_b, adults=adults_b, currency=base_curr, tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            # Date-matched currency-free fallback ONLY when primary URL carries explicit currency
                            fb_gen = (
                                se.build_google_flights_url(
                                    legs_g, cabin=cabin_b, adults=adults_b, currency=None, tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                                )
                                if base_curr
                                else ""
                            )
                        disp_g = f"{d_i}..{r_i}" if r_i else d_i
                        expanded_entries.append((disp_g, d_i, r_i, u_gen, fb_gen))
                elif base_u:
                    d0 = dates_l[0] if dates_l else ""
                    r0 = ret_dates_l[0] if ret_dates_l else ""
                    disp0 = f"{d0}..{r0}" if (d0 and r0) else d0
                    fb0 = fb_default if (base_curr and fb_default and fb_default != base_u) else ""
                    expanded_entries.append((disp0, d0, r0, base_u, fb0))

            for dt_s, dep_d_s, ret_d_s, u_s, fb_s in expanded_entries:
                _push(batch_gf, {
                    "kind": "GOOGLE_FLIGHTS_BATCH", "source": "Google Flights",
                    "itinerary_id": f"gf-batch-{bno}-{dt_s or 'all'}", "batch_no": bno,
                    "direction_side": dir_side, "origins": origins, "destinations": destinations,
                    "gf_origin_tokens": gf_o_toks, "gf_dest_tokens": gf_d_toks,
                    "destination_query": dest_q, "cabin": cabin_b, "adults": adults_b,
                    "flights": [], "route": f"{','.join(origins)}->{dest_q}",
                    "date": dt_s, "dep_date": dep_d_s, "ret_date": ret_d_s,
                    "url": u_s, "url_fallback": fb_s or None,
                })

        # Support Rule A `stage2_deep_dive.google_flights_browser_urls` (plus top-level fallback when google_flights_batches is empty)
        st2 = plan.get("stage2_deep_dive") if isinstance(plan.get("stage2_deep_dive"), dict) else {}
        gf_deep_entries = list(st2.get("google_flights_browser_urls") or [])
        if not (plan.get("google_flights_batches") or []) and not gf_deep_entries:
            gf_deep_entries = list(plan.get("google_flights_browser_urls") or [])
        cabin_bo = str(plan_q.get("cabin") or "ECONOMY")
        adults_bo = int(plan_q.get("adults") or 1)
        for g_idx, g_ent in enumerate(gf_deep_entries, 1):
            if not isinstance(g_ent, dict) or not str(g_ent.get("url") or "").strip():
                continue
            route_g = str(g_ent.get("route") or "")
            kind_g = str(g_ent.get("kind") or "").strip().upper()
            hub_g = str(g_ent.get("hub") or "").strip().upper()
            d_side_g = str(g_ent.get("direction_side") or "").strip().lower()
            anc_g = [str(a).strip().upper() for a in (g_ent.get("anchor_iatas") or []) if len(str(a).strip()) == 3]
            if not hub_g or not d_side_g:
                h_g2, ds_g2, anc_g2 = _infer_route_hub_and_dir(
                    route_g, plan_q, leg_hint=kind_g, url=str(g_ent["url"]), explicit_direction_side=d_side_g
                )
                hub_g = hub_g or h_g2
                d_side_g = d_side_g or ds_g2
                if not anc_g:
                    anc_g = anc_g2
            if d_side_g == "origins":
                ent_origs = [hub_g] if hub_g else []
                ent_dests = list(anc_g)
                if kind_g == "INBOUND_ONE_WAY":
                    ent_origs, ent_dests = ent_dests, ent_origs
                    d_side_g = "destinations"
            else:
                ent_origs = list(anc_g)
                ent_dests = [hub_g] if hub_g else []
                if kind_g == "INBOUND_ONE_WAY":
                    ent_origs, ent_dests = ent_dests, ent_origs
                    d_side_g = "origins"

            by_d_g = g_ent.get("google_flights_urls_by_date")
            if isinstance(by_d_g, dict) and by_d_g:
                for dk_g, du_g in by_d_g.items():
                    du_gs = str(du_g or "").strip()
                    if du_gs:
                        dd_g, rd_g = _split_date_spec(str(dk_g), du_gs)
                        _push(batch_gf, {
                            "kind": "GOOGLE_FLIGHTS_DEEP_DIVE", "source": "Google Flights",
                            "itinerary_id": f"gf-deep-{g_idx}-{dk_g}", "flights": [],
                            "hub": hub_g, "direction_side": d_side_g, "anchor_iatas": anc_g,
                            "origins": ent_origs, "destinations": ent_dests,
                            "route": route_g, "date": str(dk_g),
                            "dep_date": dd_g, "ret_date": rd_g,
                            "url": du_gs, "url_fallback": None,
                        })
                continue

            u_base_g = str(g_ent["url"]).strip()
            fb_base_g = str(g_ent.get("url_fallback") or "").strip()
            curr_g = _url_has_currency_param(u_base_g)
            dt_g = str(g_ent.get("date") or g_ent.get("best_date") or "")
            rt_g = str(g_ent.get("return_date") or g_ent.get("best_return_date") or "")
            disp_g = f"{dt_g}..{rt_g}" if (dt_g and rt_g and ".." not in dt_g) else dt_g
            dd_g, rd_g = _split_date_spec(disp_g, u_base_g)

            if kind_g == "OUTBOUND_ONE_WAY":
                g_pairs = [(d_i, "") for d_i in plan_dep_dates] if len(plan_dep_dates) > 1 else []
            elif kind_g == "INBOUND_ONE_WAY":
                g_pairs = [(r_i, "") for r_i in plan_ret_dates] if len(plan_ret_dates) > 1 else []
            else:
                g_pairs = list(plan_date_pairs) if len(plan_date_pairs) > 1 else []

            if g_pairs and (ent_origs or route_g):
                import search_engine as se

                r_parts_g = [p.strip().upper() for p in re.split(r"<->|->|→|⇄", route_g) if p.strip()]
                o_src_g = ent_origs or ([r_parts_g[0]] if r_parts_g else [])
                d_src_g = ent_dests or ([r_parts_g[-1]] if len(r_parts_g) >= 2 else [])
                if o_src_g and d_src_g:
                    o_tok_g = se._google_metro_target(o_src_g) if len(o_src_g) > 1 else o_src_g[0]
                    d_tok_g = se._google_metro_target(d_src_g) if len(d_src_g) > 1 else d_src_g[0]
                    if isinstance(o_tok_g, list) and len(o_tok_g) == 1:
                        o_tok_g = o_tok_g[0]
                    if isinstance(d_tok_g, list) and len(d_tok_g) == 1:
                        d_tok_g = d_tok_g[0]
                    for d_i, r_i in g_pairs:
                        if d_i == dd_g and r_i == rd_g:
                            u_i = u_base_g
                            fb_i = fb_base_g if (curr_g and fb_base_g and fb_base_g != u_base_g) else ""
                        else:
                            lgs_i = [{"origin": o_tok_g, "destination": d_tok_g, "date": d_i}]
                            if r_i:
                                lgs_i.append({"origin": d_tok_g, "destination": o_tok_g, "date": r_i})
                            u_i = se.build_google_flights_url(lgs_i, cabin=cabin_bo, adults=adults_bo, currency=curr_g)
                            fb_i = se.build_google_flights_url(lgs_i, cabin=cabin_bo, adults=adults_bo, currency=None) if curr_g else ""
                        disp_i = f"{d_i}..{r_i}" if r_i else d_i
                        _push(batch_gf, {
                            "kind": "GOOGLE_FLIGHTS_DEEP_DIVE", "source": "Google Flights",
                            "itinerary_id": f"gf-deep-{g_idx}-{disp_i}", "flights": [],
                            "hub": hub_g, "direction_side": d_side_g, "anchor_iatas": anc_g,
                            "origins": ent_origs, "destinations": ent_dests,
                            "route": route_g, "date": disp_i, "dep_date": d_i, "ret_date": r_i,
                            "url": u_i, "url_fallback": fb_i or None,
                        })
                    continue

            _push(batch_gf, {
                "kind": "GOOGLE_FLIGHTS_DEEP_DIVE", "source": "Google Flights",
                "itinerary_id": f"gf-deep-{g_idx}", "flights": [],
                "hub": hub_g, "direction_side": d_side_g, "anchor_iatas": anc_g,
                "origins": ent_origs, "destinations": ent_dests,
                "route": route_g, "date": disp_g, "dep_date": dd_g, "ret_date": rd_g,
                "url": u_base_g, "url_fallback": (fb_base_g if (curr_g and fb_base_g and fb_base_g != u_base_g) else None),
            })

    if norm_scope in ("trip", "all"):
        trip_sched = list(plan.get("trip_com_schedule") or []) + list(plan.get("trip_com_interleaved_schedule") or [])
        for tr_idx, tr in enumerate(trip_sched, 1):
            if not isinstance(tr, dict):
                continue
            hub = str(tr.get("hub") or "").strip().upper()
            route_t = str(tr.get("route") or "")
            leg_t = str(tr.get("leg") or tr.get("direction") or "")
            u_hint_t = str(tr.get("trip_com_url") or "")
            exp_dir_t = str(tr.get("direction_side") or "")
            h_inf, d_side_inf, anc_inf = _infer_route_hub_and_dir(
                route_t, plan_q, leg_hint=leg_t, url=u_hint_t, explicit_direction_side=exp_dir_t
            )
            if not hub:
                hub = h_inf
            dir_side_t = exp_dir_t or d_side_inf
            anchor_t = list(tr.get("anchor_iatas") or anc_inf)
            by_d_tr = tr.get("trip_com_urls_by_date")
            tr_entries: list[tuple[str, str]] = []
            if isinstance(by_d_tr, dict) and by_d_tr:
                tr_entries = [(str(dk).strip(), str(du).strip()) for dk, du in by_d_tr.items() if str(du or "").strip()]
            if not tr_entries:
                u = str(tr.get("trip_com_url") or "").strip()
                if u:
                    b_dt = str(tr.get("best_date") or "").strip()[:10]
                    b_rt = str(tr.get("best_return_date") or "").strip()[:10]
                    # P0-6: Expand ALL dates/pairs for multi-day OW and RT Trip.com schedules when pre-encoded dict is absent!
                    if len(plan_date_pairs) > 1 and ("ddate=" in u.lower() or "trip.com/flights/" in u.lower()):
                        for d_i, r_i in plan_date_pairs:
                            disp_ti = f"{d_i}..{r_i}" if r_i else d_i
                            u_ti = u if (d_i == b_dt and r_i == b_rt) else _replace_trip_url_dates(u, d_i, r_i)
                            tr_entries.append((disp_ti, u_ti))
                    else:
                        tr_entries = [(f"{b_dt}..{b_rt}" if (b_dt and b_rt) else b_dt, u)]
            for dt_t, u_t in tr_entries:
                dd_t, rd_t = _split_date_spec(dt_t, u_t)
                _push(wave_tr, {
                    "kind": "TRIP_COM_WAVE", "source": "Trip.com", "itinerary_id": f"trip-{hub or tr_idx}-{dt_t or 'best'}",
                    "hub": hub, "direction_side": dir_side_t, "anchor_iatas": anchor_t, "leg": leg_t,
                    "flights": [], "route": route_t,
                    "date": dt_t, "dep_date": dd_t, "ret_date": rd_t,
                    "url": u_t, "url_fallback": None,
                })
        # Support Rule A `stage2_deep_dive.trip_com_browser_urls` (plus top-level `trip_com_browser_urls` fallback when trip_sched is empty on wide >70-view windows!)
        st2 = plan.get("stage2_deep_dive") if isinstance(plan.get("stage2_deep_dive"), dict) else {}
        trip_deep_entries = list(st2.get("trip_com_browser_urls") or [])
        if not trip_sched and not trip_deep_entries:
            trip_deep_entries = list(plan.get("trip_com_browser_urls") or [])
        for t_idx, t_ent in enumerate(trip_deep_entries, 1):
            if not isinstance(t_ent, dict):
                continue
            route_t2 = str(t_ent.get("route") or "")
            kind_t2 = str(t_ent.get("kind") or "").strip().upper()
            leg_t2 = str(t_ent.get("leg") or t_ent.get("direction") or kind_t2 or "")
            u_base2 = str(t_ent.get("url") or "").strip()
            is_inbound_t2 = leg_t2.strip().upper() in ("RETURN", "INBOUND", "INBOUND_ONE_WAY", "RET", "BACK")
            exp_dir_t2 = "" if is_inbound_t2 else str(t_ent.get("direction_side") or "")
            h_inf2, d_side2, anc_inf2 = _infer_route_hub_and_dir(
                route_t2, plan_q, leg_hint=leg_t2, url=u_base2, explicit_direction_side=exp_dir_t2
            )
            eff_hub_t2 = str(t_ent.get("hub") or h_inf2).strip().upper()
            if is_inbound_t2:
                # P1-1: Inbound one-way (e.g. MAD->PVG on PVG->MAD open-jaw) MUST derive direction_side from actual inbound leg direction!
                rt_parts_t2 = [p.strip().upper() for p in re.split(r"<->|->|→|⇄", route_t2) if p.strip()]
                if eff_hub_t2 and len(rt_parts_t2) >= 2 and rt_parts_t2[0] == eff_hub_t2 and rt_parts_t2[-1] != eff_hub_t2:
                    eff_dir_t2 = "origins"
                elif eff_hub_t2 and len(rt_parts_t2) >= 2 and rt_parts_t2[-1] == eff_hub_t2 and rt_parts_t2[0] != eff_hub_t2:
                    eff_dir_t2 = "destinations"
                else:
                    eff_dir_t2 = d_side2
            else:
                eff_dir_t2 = str(t_ent.get("direction_side") or d_side2)
            by_d2 = t_ent.get("trip_com_urls_by_date")
            entries2: list[tuple[str, str]] = []
            if isinstance(by_d2, dict) and by_d2:
                entries2 = [(str(dk).strip(), str(du).strip()) for dk, du in by_d2.items() if str(du or "").strip()]
            elif u_base2:
                dd_b2, rd_b2 = _split_date_spec(str(t_ent.get("date") or ""), u_base2)
                if kind_t2 == "OUTBOUND_ONE_WAY":
                    t2_pairs = [(d_i, "") for d_i in plan_dep_dates] if len(plan_dep_dates) > 1 else []
                elif kind_t2 == "INBOUND_ONE_WAY":
                    t2_pairs = [(r_i, "") for r_i in plan_ret_dates] if len(plan_ret_dates) > 1 else []
                else:
                    t2_pairs = list(plan_date_pairs) if len(plan_date_pairs) > 1 else []
                if t2_pairs:
                    for d_i, r_i in t2_pairs:
                        disp_i2 = f"{d_i}..{r_i}" if r_i else d_i
                        u_i2 = u_base2 if (d_i == dd_b2 and r_i == rd_b2) else _replace_trip_url_dates(u_base2, d_i, r_i)
                        entries2.append((disp_i2, u_i2))
                else:
                    entries2 = [(str(t_ent.get("date") or ""), u_base2)]
            for dt_t2, u_t2 in entries2:
                dd_t2, rd_t2 = _split_date_spec(dt_t2, u_t2)
                _push(wave_tr, {
                    "kind": "TRIP_COM_WAVE", "source": "Trip.com",
                    "itinerary_id": f"trip-deep-{eff_hub_t2 or t_idx}-{dt_t2 or 'best'}",
                    "hub": eff_hub_t2,
                    "direction_side": eff_dir_t2,
                    "anchor_iatas": list(t_ent.get("anchor_iatas") or anc_inf2), "leg": leg_t2,
                    "flights": [], "route": route_t2, "date": dt_t2, "dep_date": dd_t2, "ret_date": rd_t2,
                    "url": u_t2, "url_fallback": None,
                })

    ordered = target_gf + batch_gf + target_tr + wave_tr
    return ordered[:max_items] if max_items > 0 else []


def _create_isolated_tab(cdp_base: str, timeout: float = 5.0) -> tuple[str, str]:
    """Create a dedicated about:blank tab in local Chrome and return (target_id, ws_url)."""
    new_url = f"{cdp_base}/json/new?about:blank"
    try:
        info = _cdp_http_json(new_url, method="PUT", timeout=timeout)
    except Exception:
        info = _cdp_http_json(new_url, method="GET", timeout=timeout)
    tid = str(info.get("id") or "")
    ws = str(info.get("webSocketDebuggerUrl") or "")
    if not tid or not ws:
        raise RuntimeError(f"Failed to create isolated CDP tab: {info!r}")
    return tid, ws


def _close_isolated_tab(cdp_base: str, target_id: str) -> None:
    if not target_id:
        return
    try:
        _cdp_http_json(f"{cdp_base}/json/close/{urllib.parse.quote(target_id)}", method="GET", timeout=3.0)
    except Exception:
        pass


def _navigate_and_inspect(
    ws: CDPWebSocket,
    url: str,
    *,
    page_timeout: float = 30.0,
    settle_seconds: float = 4.0,
) -> dict[str, Any]:
    """Navigate the isolated tab, wait for document.readyState=='complete', and extract title/body text."""
    nav_res = ws.call("Page.navigate", {"url": url}, timeout=page_timeout)
    nav_err = str((nav_res or {}).get("errorText") or "").strip()
    deadline = time.monotonic() + float(page_timeout)
    ready = False
    if not nav_err:
        while time.monotonic() < deadline:
            try:
                ev = ws.call(
                    "Runtime.evaluate",
                    {"expression": "document.readyState", "returnByValue": True},
                    timeout=min(5.0, max(1.0, deadline - time.monotonic())),
                )
                state = str((ev.get("result") or {}).get("value") or "")
                if state == "complete":
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if settle_seconds > 0:
            time.sleep(min(settle_seconds, max(0.0, deadline - time.monotonic())))
    ev_info = ws.call(
        "Runtime.evaluate",
        {
            "expression": (
                "(() => {"
                "  const bodyText = (document.body && document.body.innerText) ? document.body.innerText : '';"
                "  let pageCurrency = '';"
                "  const btns = Array.from(document.querySelectorAll('button, [role=\"button\"], footer'));"
                "  for (const el of btns) {"
                "    const t = (el.innerText || '').trim();"
                "    if (!t || t.length > 160) continue;"
                "    const m = t.match(/\\b(JPY|CNY|USD|EUR|GBP|HKD|SGD|AUD|CAD)\\b/);"
                "    if (m && (/currency|货币|通貨|¥|￥|\\$|€|£/i.test(t) || el.tagName === 'BUTTON')) {"
                "      pageCurrency = m[1]; break;"
                "    }"
                "  }"
                "  let rawCards = [];"
                "  if (location.hostname.includes('google.')) {"
                "    rawCards = Array.from(document.querySelectorAll('li, [role=\"listitem\"]'))"
                "      .map(el => (el.innerText || '').trim())"
                "      .filter(t => t.length > 25 && t.length < 600 && /(?:hr|min|nonstop|stop|小时|分钟|直飞|经停)/i.test(t) && /[A-Z]{3}\\s*[–\\-—]\\s*[A-Z]{3}/.test(t));"
                "  } else if (location.hostname.includes('trip.com')) {"
                "    rawCards = Array.from(document.querySelectorAll('.f-info-head'))"
                "      .map(el => (el.innerText || '').trim())"
                "      .filter(t => t.length > 25 && t.length < 520);"
                "  }"
                "  const cardText = rawCards.length ? rawCards.slice(0, 30).join('\\n---\\n') : '';"
                "  const _isVisibleActive = (el) => {"
                "    if (!el) return false;"
                "    if (el.hidden || el.getAttribute('aria-hidden') === 'true') return false;"
                "    const cs = window.getComputedStyle ? window.getComputedStyle(el) : null;"
                "    if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') === 0)) return false;"
                "    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;"
                "    if (r && r.width <= 1 && r.height <= 1) return false;"
                "    return true;"
                "  };"
                "  const strictCap = Array.from(document.querySelectorAll('iframe[src*=\"turnstile\"], iframe[src*=\"recaptcha\"], iframe[src*=\"hcaptcha\"], iframe[src*=\"datadome\"], iframe[src*=\"captcha-delivery\"], .cf-turnstile, .g-recaptcha, .h-captcha, #cf-challenge-running')).some(_isVisibleActive);"
                "  const genericCap = Array.from(document.querySelectorAll('[id*=\"captcha\" i], [class*=\"captcha\" i]')).some(el => _isVisibleActive(el) && (el.querySelector('iframe, input, canvas, svg') || ((el.innerText || '').trim().length >= 8)));"
                "  const hasCaptchaDom = Boolean(strictCap || genericCap);"
                "  return JSON.stringify({title: document.title || '', url: location.href || '', text: bodyText.slice(0, 24000), card_text: cardText.slice(0, 16000), raw_cards: rawCards.slice(0, 320), page_currency: pageCurrency, has_captcha_dom: hasCaptchaDom});"
                "})()"
            ),
            "returnByValue": True,
        },
        timeout=10.0,
    )
    raw_json = str((ev_info.get("result") or {}).get("value") or "{}")
    try:
        info = json.loads(raw_json)
    except Exception:
        info = {"title": "", "url": url, "text": ""}
    info["ready_complete"] = ready
    info["error_text"] = nav_err
    return info


def _capture_screenshot_png(ws: CDPWebSocket, out_png: Path, *, page_timeout: float = 25.0, full_page: bool = True) -> str:
    try:
        shot = ws.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": bool(full_page)}, timeout=min(20.0, page_timeout))
        b64 = str(shot.get("data") or "")
        if b64:
            raw_png = base64.b64decode(b64)
            if len(raw_png) >= 1024:
                out_png.parent.mkdir(parents=True, exist_ok=True)
                out_png.write_bytes(raw_png)
                return str(out_png)
    except Exception:
        pass
    return ""


def _resolve_task_dates(task: dict[str, Any], active_url: str) -> tuple[str, str]:
    """Return (dep_date, ret_date) preserving full dep..ret pairs from explicit fields, date spec, and URL params."""
    exp_d = str(task.get("dep_date") or "").strip()[:10]
    exp_r = str(task.get("ret_date") or "").strip()[:10]
    dep_d = exp_d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", exp_d) else ""
    ret_d = exp_r if re.fullmatch(r"\d{4}-\d{2}-\d{2}", exp_r) else ""

    raw = str(task.get("date") or "").strip()
    if ".." in raw:
        p0, p1 = [x.strip() for x in raw.split("..", 1)]
        if not dep_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p0[:10]):
            dep_d = p0[:10]
        if not ret_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p1[:10]):
            ret_d = p1[:10]
    elif not dep_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        dep_d = raw

    m_dd = re.search(r"[?&](?:ddate|date)=(\d{4}-\d{2}-\d{2})\b", active_url or "")
    m_rd = re.search(r"[?&]rdate=(\d{4}-\d{2}-\d{2})\b", active_url or "")
    if not dep_d and m_dd:
        dep_d = m_dd.group(1)
    if not ret_d and m_rd:
        ret_d = m_rd.group(1)

    if not dep_d:
        m_iso = re.search(r"(20\d{2}-\d{2}-\d{2})", active_url or "")
        if m_iso:
            dep_d = m_iso.group(1)
    if not dep_d and "," in raw:
        parts = [p.strip() for p in raw.split(",") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.strip())]
        if len(parts) == 1:
            dep_d = parts[0]
    return dep_d, ret_d


def _resolve_task_date(task: dict[str, Any], active_url: str) -> str:
    dep_d, _ = _resolve_task_dates(task, active_url)
    return dep_d


def _host_key_for_url(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").strip().lower()
    except Exception:
        return ""


_MULTI_LABEL_PUBLIC_SUFFIXES: set[str] = {
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "com.hk", "org.hk", "edu.hk", "gov.hk",
    "com.tw", "org.tw", "edu.tw", "gov.tw",
    "com.sg", "org.sg", "edu.sg", "gov.sg",
    "co.kr", "or.kr", "ne.kr",
    "com.my", "com.br", "com.mx", "com.tr", "co.nz", "co.za", "co.in", "com.vn", "co.th", "com.ph", "co.id",
}


def _registrable_domain(host: str) -> str:
    h = str(host or "").strip().lower().rstrip(".")
    if not h:
        return ""
    parts = [p for p in h.split(".") if p]
    if len(parts) <= 2:
        return h
    if ".".join(parts[-2:]) in _MULTI_LABEL_PUBLIC_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _normalize_blocked_source_name(raw_src: str) -> str:
    s = str(raw_src or "").strip()
    if not s:
        return ""
    if "://" in s:
        return _source_key_for_url(s, "")
    su = s.upper().replace("-", "_").replace(" ", "_")
    if su in ("GOOGLE_FLIGHTS", "GOOGLE", "GF", "GOOGLE_FLIGHTS_HTML", "BROWSER_GOOGLE_FLIGHTS"):
        return "Google Flights"
    if su in ("TRIP", "TRIP_COM", "TRIP.COM", "CTRIP", "BROWSER_TRIP_COM"):
        return "Trip.com"
    if su in ("KIWI", "KIWI.COM", "KIWI_DIRECT", "KIWI_MCP", "KIWI_GRAPHQL", "SKYPICKER"):
        return "Kiwi"
    if su in ("RYANAIR",):
        return "Ryanair"
    if su in ("WIZZ", "WIZZAIR", "WIZZ_AIR"):
        return "Wizz Air"
    if "." in s and "/" not in s:
        return _source_key_for_url(f"https://{s}", "")
    return s


def _source_key_for_url(url: str, fallback_seller: str = "") -> str:
    """Resolve canonical source strictly prioritizing actual URL hostname before fallback_seller (P0-3 & #14)."""
    host = _host_key_for_url(url)
    if host:
        if host == "trip.com" or host.endswith(".trip.com") or host == "ctrip.com" or host.endswith(".ctrip.com"):
            return "Trip.com"
        if host == "google.com" or ".google." in f".{host}." or host.startswith("google."):
            return "Google Flights"
        if host == "kiwi.com" or host.endswith(".kiwi.com") or host == "skypicker.com" or host.endswith(".skypicker.com"):
            return "Kiwi"
        if host == "ryanair.com" or host.endswith(".ryanair.com"):
            return "Ryanair"
        if host == "wizzair.com" or host.endswith(".wizzair.com"):
            return "Wizz Air"
        reg = _registrable_domain(host)
        return reg or host
    norm_fb = _normalize_blocked_source_name(fallback_seller)
    return norm_fb or "Browser"


_POS_LOCALE_SEG_RE = re.compile(
    r"^(?:[a-z]{2}-[a-z]{2,4}|zh|en|cn|us|uk|gb|eu|hk|tw|jp|kr|sg|au|ca|de|fr|es|it|nl|global|intl|worldwide)$",
    re.IGNORECASE,
)


def _login_pos_key_for_url(url: str) -> tuple[str, bool]:
    """Return (pos_scoped_key, has_explicit_pos) so /zh-CN/book login wall NEVER blocks /en-US/book or /en-ww/ on the same host (P1-POS)."""
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return "", False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "", False
    pos_tok = ""
    segs = [seg.strip().lower() for seg in (parsed.path or "").split("/") if seg.strip()]
    if segs and _POS_LOCALE_SEG_RE.fullmatch(segs[0]):
        pos_tok = segs[0]
    if not pos_tok and parsed.query:
        qs = urllib.parse.parse_qs(parsed.query)
        for qk in ("locale", "lang", "market", "pos", "site", "country", "region"):
            vals = qs.get(qk)
            if vals and str(vals[0]).strip():
                pos_tok = f"{qk}={str(vals[0]).strip().lower()}"
                break
    if pos_tok:
        return f"{host}|{pos_tok}", True
    return host, False


def _is_search_list_url(url: str) -> bool:
    """True when URL is a flight search results/selection/explore list page rather than a checkout/booking deeplink (P0-7)."""
    u = str(url or "").strip()
    if not u:
        return False
    try:
        parsed = urllib.parse.urlparse(u)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower()
    path = (parsed.path or "").strip().lower()
    query = (parsed.query or "").strip().lower()
    frag = (parsed.fragment or "").strip().lower()
    path_and_frag = f"{path}#{frag}" if frag else path
    if (host == "google.com" or ".google." in f".{host}.") and ("/travel/flights" in path or "/travel/explore" in path):
        if "/booking" not in path:
            return True
    if host == "trip.com" or host.endswith(".trip.com"):
        if "/flights/showfarefirst" in path or "/flights/list" in path:
            return True
        if "/flights/" in path and "/tickets-" in path and "/book" not in path and "/checkout" not in path:
            return True
    if (host == "ryanair.com" or host.endswith(".ryanair.com")) and "/trip/flights/select" in path_and_frag:
        return True
    if (host == "wizzair.com" or host.endswith(".wizzair.com")) and "/booking/select-flight" in path_and_frag:
        return True
    if (host == "kiwi.com" or host.endswith(".kiwi.com")) and ("/search/results" in path or "/search/tiles" in path):
        return True
    if ("skyscanner." in host) and "/transport/flights/" in path and "/book" not in path:
        return True
    if "/search" in path and ("tfs=" in query or ("ddate=" in query and "acity=" in query)):
        return True
    return False


def _extract_initial_blocked_sources(raw_or_plan: dict[str, Any] | None) -> set[str]:
    """Propagate real CAPTCHA blocks from search-stage captcha_blocked_sources and coverage (P0-1; excludes 403/LOGIN_WALL/429)."""
    out: set[str] = set()
    if not isinstance(raw_or_plan, dict):
        return out
    containers: list[dict[str, Any]] = [raw_or_plan]
    for sub_k in ("browser_verification_plan", "browser_only_plan"):
        sub = raw_or_plan.get(sub_k)
        if isinstance(sub, dict):
            containers.append(sub)
    for obj in containers:
        for bs in obj.get("captcha_blocked_sources") or []:
            nb = _normalize_blocked_source_name(str(bs or ""))
            if nb:
                out.add(nb)
        for cov in obj.get("coverage") or []:
            if not isinstance(cov, dict):
                continue
            st = str(cov.get("status") or "").strip().upper()
            if st == "BLOCKED_BY_CAPTCHA":
                raw_s = str(cov.get("provider") or cov.get("source") or "").strip()
                nb = _normalize_blocked_source_name(raw_s)
                if nb:
                    out.add(nb)
    return out


def _expand_iata_tokens_with_metros(tokens: list[str] | set[str]) -> set[str]:
    """Expand 3-letter IATA codes, Google metro MIDs, and city names into their full set of acceptable airport IATAs."""
    out: set[str] = set()
    try:
        import search_engine as se

        metro_groups = se._METRO_CITY_GROUPS
        mid_to_city = {v.lower(): k for k, v in se._GOOGLE_METRO_MIDS.items()}
        city_aliases = se._GOOGLE_SINGLE_AIRPORT_CITY_ALIASES
    except Exception:
        metro_groups = ()
        mid_to_city = {}
        city_aliases = {}

    def _add_with_metro(code: str) -> None:
        cu = code.strip().upper()
        if len(cu) == 3 and cu.isalpha():
            out.add(cu)
            for _mn, members in metro_groups:
                if cu in members:
                    out.update(members)

    for raw in tokens or []:
        s = str(raw or "").strip()
        if not s:
            continue
        for part in re.split(r"[,/|]+", s):
            p = part.strip()
            if not p:
                continue
            pl = p.lower()
            if pl in mid_to_city:
                city_n = mid_to_city[pl]
                for mn, members in metro_groups:
                    if mn.lower() == city_n.lower():
                        out.update(members)
                continue
            if pl in city_aliases:
                _add_with_metro(city_aliases[pl])
                continue
            matched_metro = False
            for mn, members in metro_groups:
                if mn.lower() == pl:
                    out.update(members)
                    matched_metro = True
                    break
            if matched_metro:
                continue
            if len(p) == 3 and p.isalpha():
                _add_with_metro(p)
    return out


def _gf_task_expected_endpoints(task: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Compute (expected_dep_iatas, expected_arr_iatas) for a Google Flights task (P1-Endpoints)."""
    orig_toks: list[str] = []
    dest_toks: list[str] = []
    for k in ("origins", "gf_origin_tokens"):
        val = task.get(k)
        if isinstance(val, list):
            orig_toks.extend(str(x) for x in val if x)
    for k in ("destinations", "gf_dest_tokens"):
        val = task.get(k)
        if isinstance(val, list):
            dest_toks.extend(str(x) for x in val if x)
    dq = str(task.get("destination_query") or "").strip()
    if dq and not dest_toks:
        dest_toks.append(dq)

    route_s = str(task.get("route") or "").strip()
    if route_s:
        r_parts = [p.strip() for p in re.split(r"<->|->|→|⇄", route_s) if p.strip()]
        if len(r_parts) >= 2:
            if not orig_toks:
                orig_toks.append(r_parts[0])
            if not dest_toks:
                dest_toks.append(r_parts[-1])

    exp_dep = _expand_iata_tokens_with_metros(orig_toks)
    exp_arr = _expand_iata_tokens_with_metros(dest_toks)
    return exp_dep, exp_arr


def run_cdp_verification(
    plan: dict[str, Any],
    *,
    cdp_url: str = "http://127.0.0.1:9222",
    scope: str = "targets",
    max_items: int = 160,
    sources: list[str] | None = None,
    evidence_dir: Path | None = None,
    delay_min: float = 3.0,
    delay_max: float = 6.0,
    page_timeout: float = 30.0,
    interactive: bool = False,
    max_trip_queries: int = 70,
    base_itineraries: list[dict[str, Any]] | None = None,
    discover_new_max_cny: float | None = None,
    starvation_followup: bool = True,
    verify_l3: bool = False,
    max_l3: int = 6,
    transient_backoff_min: float = 15.0,
    transient_backoff_max: float = 30.0,
    initial_blocked_sources: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Execute slow-paced read-only card-level verification (+ optional L3 checkout audit) against local Chrome CDP."""
    from ranking_engine import assign_segments_to_tickets
    from time_gate import load_airports, parse_dt_to_utc

    _ = interactive  # Preserved for API compatibility; policy strictly forbids waiting out / re-navigating CAPTCHAs.
    trip_l3_decouple_limit = 24
    effective_max_trip_views = min(max(0, int(max_trip_queries)), 70)
    trip_queries_run = 0
    trip_retries_run = 0

    _TRANSIENT_NAV_ERRS = (
        "ERR_TIMED_OUT", "ERR_CONNECTION_RESET", "ERR_CONNECTION_ABORTED",
        "ERR_NETWORK_CHANGED", "ERR_INTERNET_DISCONNECTED", "ERR_EMPTY_RESPONSE",
    )
    _EXPLICIT_NO_FARE_RE = re.compile(
        r"no\s+(?:options|flights|results)\s+(?:matching|found|available)|sorry,\s*we\s+couldn['’]t\s+find|"
        r"no\s+matching\s+flights|无符合条件的航班|暂无直飞或中转航班|没有找到符合条件的航班|未找到符合条件的航班",
        re.IGNORECASE,
    )

    def _sleep_transient_backoff() -> None:
        if float(transient_backoff_max) > 0.0:
            lo = max(0.0, float(transient_backoff_min))
            hi = max(lo, float(transient_backoff_max))
            time.sleep(random.uniform(lo, hi))

    def _navigate_with_transient_retry(
        ws_obj: CDPWebSocket,
        nav_url: str,
        *,
        settle: float,
        is_trip: bool = False,
        max_attempts: int = 2,
    ) -> tuple[dict[str, Any], str, str, int, int]:
        """R2 Branch A: Strictly 1 backoff retry (15-30s) ONLY on non-CAPTCHA transient timeouts/resets/502-504; NEVER retries CAPTCHA/LOGIN/403/non-transient NAV_ERROR.
        Returns (info, status, reason, retries_used, navs_made)."""
        nonlocal trip_queries_run, trip_retries_run
        eff_max_att = max(1, min(2, int(max_attempts)))
        last_exc: Exception | None = None
        navs_made = 0
        for attempt in range(eff_max_att):
            if is_trip:
                if trip_queries_run >= effective_max_trip_views:
                    return (
                        {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                        "SKIPPED_SESSION_CAP",
                        f"Trip.com L1/L2 view cap ({effective_max_trip_views}) reached before navigation.",
                        max(0, navs_made - 1),
                        navs_made,
                    )
                trip_queries_run += 1
                if attempt > 0:
                    trip_retries_run += 1
            navs_made += 1
            try:
                inf = _navigate_and_inspect(ws_obj, nav_url, page_timeout=page_timeout, settle_seconds=settle)
                nav_err_txt = str(inf.get("error_text") or "").strip()
                ready_ok = inf.get("ready_complete", True) is not False
                st, rsn = detect_page_status(
                    inf.get("title", ""),
                    inf.get("text", ""),
                    inf.get("url", "") or nav_url,
                    error_text=nav_err_txt,
                    has_captcha_dom=bool(inf.get("has_captcha_dom")),
                )
                if st in ("BLOCKED_BY_CAPTCHA", "LOGIN_WALL", "BLOCKED_BY_ACCESS_DENIED", "OOPS_ERROR"):
                    return inf, st, rsn, attempt, navs_made
                if st == "TRANSIENT_HTTP_ERROR":
                    if attempt + 1 < eff_max_att:
                        _sleep_transient_backoff()
                        continue
                    return inf, "TIMEOUT_RETRY_EXHAUSTED", f"Transient HTTP error persisted ({rsn})", attempt, navs_made
                # Check NAV_ERROR BEFORE ready_ok so non-transient NAV_ERROR (e.g. ERR_NAME_NOT_RESOLVED) NEVER retries!
                if st == "NAV_ERROR":
                    if any(tok in nav_err_txt.upper() for tok in _TRANSIENT_NAV_ERRS):
                        if attempt + 1 < eff_max_att:
                            _sleep_transient_backoff()
                            continue
                        return inf, "TIMEOUT_RETRY_EXHAUSTED", f"Transient network error persisted ({rsn})", attempt, navs_made
                    return inf, "FAILED", rsn, attempt, navs_made
                # Completed short page without challenge markers is NOT a network timeout!
                if st == "EMPTY_PAGE" and ready_ok:
                    return inf, "FAILED", "Page completed loading with empty/minimal body (non-transient; no retry).", attempt, navs_made
                is_transient_err = (not ready_ok)
                if is_transient_err:
                    if attempt + 1 < eff_max_att:
                        _sleep_transient_backoff()
                        continue
                    return inf, "TIMEOUT_RETRY_EXHAUSTED", f"Transient page timeout/incomplete render persisted ({rsn or 'readyState!=complete'})", attempt, navs_made
                return inf, st, rsn, attempt, navs_made
            except (TimeoutError, ConnectionResetError, BrokenPipeError, ConnectionAbortedError, socket.timeout) as exc:
                last_exc = exc
                if attempt + 1 < eff_max_att:
                    _sleep_transient_backoff()
                    continue
                return (
                    {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                    "TIMEOUT_RETRY_EXHAUSTED",
                    f"Transient network/page timeout persisted: {last_exc}",
                    attempt,
                    navs_made,
                )
            except Exception as exc:
                return (
                    {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                    "FAILED",
                    f"Non-transient CDP error: {exc}",
                    attempt,
                    navs_made,
                )
        return {"title": "", "url": nav_url, "text": "", "raw_cards": []}, "TIMEOUT_RETRY_EXHAUSTED", str(last_exc or "Timeout"), max(0, navs_made - 1), navs_made

    plan_q = plan.get("query") if isinstance(plan.get("query"), dict) else {}
    dep_after_local_cdp = str(plan_q.get("depart_after_local") or "").strip()
    dep_after_tz_cdp = str(plan_q.get("depart_after_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    dep_cutoff_utc_cdp: datetime | None = None
    if dep_after_local_cdp:
        try:
            dep_cutoff_utc_cdp = parse_dt_to_utc(dep_after_local_cdp, dep_after_tz_cdp)
        except Exception:
            dep_cutoff_utc_cdp = None

    arr_before_local_cdp = str(plan_q.get("arrive_before_local") or "").strip()
    arr_before_tz_cdp = str(plan_q.get("arrive_before_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    arr_cutoff_utc_cdp: datetime | None = None
    if arr_before_local_cdp:
        try:
            arr_cutoff_utc_cdp = parse_dt_to_utc(arr_before_local_cdp, arr_before_tz_cdp)
        except Exception:
            arr_cutoff_utc_cdp = None

    cdp_base = cdp_url.rstrip("/")
    probe = probe_cdp(cdp_base)
    if not probe.get("ok"):
        return {"status": "CDP_UNAVAILABLE", "probe": probe, "checks": [], "l3_checks": [], "extra_payload": {"itineraries": [], "coverage": []}}
    cdp_base = str(probe.get("cdp_url") or cdp_base).rstrip("/")

    all_matching_tasks = collect_plan_tasks(plan, scope=scope, max_items=100000, sources=sources)
    tasks = all_matching_tasks[: max(1, int(max_items))]
    unexecuted_tasks: list[dict[str, Any]] = [
        {"kind": t.get("kind"), "source": t.get("source"), "route": t.get("route"), "date": t.get("date"), "url": t.get("url"), "reason": "TRUNCATED_BY_MAX_ITEMS"}
        for t in all_matching_tasks[len(tasks):]
    ]
    unexecuted_explore_urls: list[dict[str, Any]] = []
    st1_exp = plan.get("stage1_explore_radar")
    if isinstance(st1_exp, dict):
        for ek, ev in st1_exp.items():
            if isinstance(ev, str) and ev.startswith("http"):
                unexecuted_explore_urls.append({"key": ek, "url": ev})
            elif isinstance(ev, list):
                for item_e in ev:
                    if isinstance(item_e, dict) and str(item_e.get("url") or "").startswith("http"):
                        unexecuted_explore_urls.append({"key": ek, "route": item_e.get("route") or "", "url": item_e["url"]})
                    elif isinstance(item_e, str) and item_e.startswith("http"):
                        unexecuted_explore_urls.append({"key": ek, "url": item_e})
    has_nonempty_plan_entries = bool(
        (plan.get("google_flights_batches") or [])
        or (plan.get("trip_com_schedule") or [])
        or (plan.get("trip_com_interleaved_schedule") or [])
        or (plan.get("cross_verify_targets") or [])
        or ((plan.get("stage2_deep_dive") or {}).get("google_flights_browser_urls") if isinstance(plan.get("stage2_deep_dive"), dict) else [])
        or ((plan.get("stage2_deep_dive") or {}).get("trip_com_browser_urls") if isinstance(plan.get("stage2_deep_dive"), dict) else [])
    )
    plan_parse_warning = "PLAN_ENTRIES_PRODUCED_ZERO_TASKS" if (has_nonempty_plan_entries and not all_matching_tasks and not sources) else ""

    if evidence_dir is not None:
        evidence_dir.mkdir(parents=True, exist_ok=True)

    airports = load_airports()
    base_index = index_base_itineraries(base_itineraries, airports=airports)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    checks: list[dict[str, Any]] = []
    l3_checks: list[dict[str, Any]] = []
    extra_itineraries: list[dict[str, Any]] = []
    unverified_browser_leads: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    # P0-1: Seed blocked_sources from search-stage captcha_blocked_sources + coverage BLOCKED_BY_CAPTCHA!
    blocked_sources: set[str] = _extract_initial_blocked_sources(plan)
    for _init_bs in (initial_blocked_sources or []):
        _nb = _normalize_blocked_source_name(str(_init_bs or ""))
        if _nb:
            blocked_sources.add(_nb)
    blocked_login_hosts: set[str] = set()
    captured_cards: list[dict[str, Any]] = []
    starved_followups: list[dict[str, Any]] = []
    unexecuted_starved_followups: list[dict[str, Any]] = []
    unexecuted_l3_tasks: list[dict[str, Any]] = []
    date_resolution_failed_count = 0
    matched_peer_cny_by_base_id: dict[str, float] = {}
    filtered_by_budget_count = 0

    def _record_captcha_block(req_src: str, req_url: str, landed_url: str = "") -> None:
        for cand_s in (
            _normalize_blocked_source_name(req_src),
            _source_key_for_url(req_url, ""),
            _source_key_for_url(landed_url, ""),
        ):
            if cand_s and cand_s != "Browser":
                blocked_sources.add(cand_s)

    def _source_is_blocked(req_src: str, req_url: str) -> str:
        for cand_s in (_normalize_blocked_source_name(req_src), _source_key_for_url(req_url, "")):
            if cand_s and cand_s in blocked_sources:
                return cand_s
        return ""

    def _is_login_blocked(url_chk: str) -> str:
        pos_k, has_pos = _login_pos_key_for_url(url_chk)
        host_k = _host_key_for_url(url_chk)
        if pos_k and pos_k in blocked_login_hosts:
            return pos_k
        if (not has_pos) and host_k and host_k in blocked_login_hosts:
            return host_k
        return ""

    def _record_login_wall(req_url: str, landed_url: str = "") -> None:
        req_pos, req_has_pos = _login_pos_key_for_url(req_url)
        land_pos, land_has_pos = _login_pos_key_for_url(landed_url)
        req_host = _host_key_for_url(req_url)
        land_host = _host_key_for_url(landed_url)
        if req_pos:
            blocked_login_hosts.add(req_pos)
        if land_pos and (land_has_pos or (not req_has_pos) or (land_host != req_host)):
            blocked_login_hosts.add(land_pos)

    def _card_passes_cutoffs(pc: dict[str, Any]) -> bool:
        if dep_cutoff_utc_cdp is not None:
            try:
                d_ap_c = str(pc.get("dep_iata") or "").strip().upper()
                d_tz_c = ((airports.get(d_ap_c) or {}).get("tz") if d_ap_c else None) or dep_after_tz_cdp
                if parse_dt_to_utc(f"{pc['dep_date']}T{pc['dep_hm']}:00", d_tz_c) < dep_cutoff_utc_cdp:
                    return False
            except Exception:
                pass
        if arr_cutoff_utc_cdp is not None:
            try:
                a_ap_c = str(pc.get("arr_iata") or "").strip().upper()
                a_tz_c = ((airports.get(a_ap_c) or {}).get("tz") if a_ap_c else None) or arr_before_tz_cdp
                if parse_dt_to_utc(f"{pc['arr_date']}T{pc['arr_hm']}:00", a_tz_c) >= arr_cutoff_utc_cdp:
                    return False
            except Exception:
                pass
        return True

    effective_tasks_planned = len(tasks)
    effective_tasks_available = len(all_matching_tasks)

    target_id = ""
    try:
        target_id, ws_url = _create_isolated_tab(cdp_base)
        with CDPWebSocket(ws_url, timeout=page_timeout) as ws:
            ws.call("Page.enable")
            ws.call("Runtime.enable")
            gf_stage_tasks = [t for t in tasks if str(t.get("source") or "") != "Trip.com"]
            trip_stage_tasks = [t for t in tasks if str(t.get("source") or "") == "Trip.com"]

            def _record_skip(task_s: dict[str, Any], st_s: str, rsn_s: str) -> None:
                src_s = str(task_s.get("source") or "Browser")
                p_struct = "ROUND_TRIP" if (str(task_s.get("ret_date") or "").strip() or str(task_s.get("trip_type") or "") == "ROUND_TRIP") else "ONE_WAY"
                checks.append({**task_s, "active_url": str(task_s.get("url") or ""), "status": st_s, "reason": rsn_s})
                unexecuted_tasks.append({
                    "kind": task_s.get("kind"), "source": src_s, "route": task_s.get("route"),
                    "date": task_s.get("date"), "url": task_s.get("url"), "reason": st_s,
                })
                coverage_rows.append({
                    "unit_key": f"{src_s}|CDP|{task_s.get('route')}|{task_s.get('date')}", "source": src_s,
                    "purchase_structure": p_struct,
                    "dep_iata": str(task_s.get("route") or "").split("->")[0][:3],
                    "dest_scope": str(task_s.get("route") or "").split("->")[-1][:3],
                    "date_cond": str(task_s.get("date") or ""), "planned": 1, "attempted": 0, "status": st_s,
                    "queried_at_utc": now_iso, "evidence": str(task_s.get("url") or ""), "error_detail": rsn_s,
                    "remediation": "Open URL manually or continue in a fresh cooled session.",
                })

            def _execute_stage_tasks(stage_list: list[dict[str, Any]], *, step_offset: int, total_n: int) -> None:
                nonlocal date_resolution_failed_count
                for local_idx, task in enumerate(stage_list):
                    idx = step_offset + local_idx
                    src = str(task.get("source") or "Browser")
                    active_url = str(task["url"])
                    blk_hit = _source_is_blocked(src, active_url)
                    if blk_hit:
                        _record_skip(task, "SKIPPED_SOURCE_BLOCKED", f"{blk_hit} hit CAPTCHA/anti-bot earlier")
                        continue
                    login_hit = _is_login_blocked(active_url)
                    if login_hit:
                        _record_skip(task, "SKIPPED_HOST_LOGIN_WALL", f"POS {login_hit} hit LOGIN_WALL earlier (POS-scoped halt)")
                        continue
                    if src == "Trip.com" and trip_queries_run >= effective_max_trip_views:
                        _record_skip(task, "SKIPPED_SESSION_CAP", f"Trip.com L1/L2 view cap ({effective_max_trip_views}) reached (anti-bot budget guard).")
                        continue
                    if idx > 0 and delay_max > 0:
                        time.sleep(random.uniform(max(0.0, float(delay_min)), max(float(delay_min), float(delay_max))))
                    try:
                        sys.stderr.write(f"[flight-monitor] verify-cdp {idx+1}/{max(total_n, idx+1)} {src} {task.get('route')} {task.get('date')}\n")
                        sys.stderr.flush()
                    except Exception:
                        pass

                    fallback_used = False
                    settle_s = 0.0 if delay_max <= 0 else 4.0
                    info, status, reason, retries_used, _navs_used = _navigate_with_transient_retry(
                        ws, active_url, settle=settle_s, is_trip=(src == "Trip.com")
                    )

                    # P0-5: ONLY switch to date-matched currency-free fallback when active_url actually had a currency param!
                    fb_cand = str(task.get("url_fallback") or "").strip()
                    if (
                        status == "OOPS_ERROR"
                        and fb_cand
                        and fb_cand != active_url
                        and _url_has_currency_param(active_url)
                        and not _url_has_currency_param(fb_cand)
                    ):
                        active_url = fb_cand
                        fallback_used = True
                        if delay_max > 0:
                            time.sleep(1.5)
                        info, status, reason, retries_used, _navs_used = _navigate_with_transient_retry(
                            ws, active_url, settle=settle_s, is_trip=(src == "Trip.com")
                        )

                    p_struct = "ROUND_TRIP" if (str(task.get("ret_date") or "").strip() or str(task.get("trip_type") or "") == "ROUND_TRIP") else "ONE_WAY"
                    if status == "SKIPPED_SESSION_CAP":
                        _record_skip(task, status, reason)
                        continue

                    if status == "BLOCKED_BY_CAPTCHA":
                        _record_captcha_block(src, active_url, str(info.get("url") or ""))
                        checks.append({**task, "active_url": active_url, "landed_url": str(info.get("url") or active_url), "fallback_used": fallback_used, "status": status, "reason": reason})
                        coverage_rows.append({
                            "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                            "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                            "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1, "status": status,
                            "queried_at_utc": now_iso, "evidence": active_url, "error_detail": reason, "remediation": "Open URL manually in Chrome without automation.",
                        })
                        continue

                    if status == "LOGIN_WALL":
                        # P1-POS: POS/path-prefix-scoped halt so /zh-CN/book does NOT block /en-US/book on the same host
                        _record_login_wall(active_url, str(info.get("url") or ""))
                        checks.append({**task, "active_url": active_url, "landed_url": str(info.get("url") or active_url), "fallback_used": fallback_used, "status": status, "reason": reason})
                        coverage_rows.append({
                            "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                            "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                            "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1, "status": status,
                            "queried_at_utc": now_iso, "evidence": active_url, "error_detail": reason, "remediation": "Switch to guest/global POS or check manually.",
                        })
                        continue

                    if status in ("TIMEOUT_RETRY_EXHAUSTED", "BLOCKED_BY_ACCESS_DENIED", "FAILED", "OOPS_ERROR"):
                        checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason, "retries": retries_used})
                        coverage_rows.append({
                            "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                            "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                            "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": status,
                            "queried_at_utc": now_iso, "evidence": active_url, "error_detail": reason, "remediation": "Verify manually if needed.",
                        })
                        continue

                    raw_cards = list(info.get("raw_cards") or []) if isinstance(info.get("raw_cards"), list) else []
                    trip_sorts: list[str] = []
                    if status == "OK" and src == "Trip.com":
                        tr_prep = _prepare_trip_com_cheapest_view(ws, settle_seconds=0.0 if delay_max <= 0 else 2.2)
                        trip_sorts = list(tr_prep.get("sort_tabs") or [])
                        tr_bt = str(tr_prep.get("body_text") or "")
                        tr_post_url = str(tr_prep.get("url") or "") or str(info.get("url") or "") or active_url
                        tr_post_title = str(tr_prep.get("title") or "")
                        if tr_bt or tr_prep.get("has_captcha_dom") or tr_post_url != active_url:
                            post_st, post_rsn = detect_page_status(
                                tr_post_title, tr_bt, tr_post_url, has_captcha_dom=bool(tr_prep.get("has_captcha_dom"))
                            )
                            if post_st == "BLOCKED_BY_CAPTCHA":
                                _record_captcha_block(src, active_url, tr_post_url)
                                checks.append({**task, "active_url": active_url, "landed_url": tr_post_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Open URL manually in Chrome without automation.",
                                })
                                continue
                            if post_st == "LOGIN_WALL":
                                _record_login_wall(active_url, tr_post_url)
                                checks.append({**task, "active_url": active_url, "landed_url": tr_post_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Switch to guest/global POS or check manually.",
                                })
                                continue
                            if post_st in ("BLOCKED_BY_ACCESS_DENIED", "OOPS_ERROR"):
                                checks.append({**task, "active_url": active_url, "landed_url": tr_post_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Verify manually if needed.",
                                })
                                continue
                        if not tr_prep.get("reset_confirmed"):
                            rem_f = tr_prep.get("remaining_active_filters") or []
                            fail_rsn = f"Trip.com filter reset / Cheapest view unconfirmed ({tr_prep.get('error') or rem_f or 'Cheapest tab not positively active'}); refusing pre-reset cards as bare lowest."
                            checks.append({
                                **task, "active_url": active_url, "fallback_used": fallback_used,
                                "status": "FILTER_RESET_FAILED", "reason": fail_rsn, "trip_sort_tabs": trip_sorts,
                                "cards_parsed": 0, "raw_cards_count": len(raw_cards),
                            })
                            coverage_rows.append({
                                "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": "FILTER_RESET_FAILED",
                                "queried_at_utc": now_iso, "evidence": active_url, "error_detail": fail_rsn, "remediation": "Re-open Trip.com and manually uncheck Nonstop/Checked baggage.",
                            })
                            continue
                        raw_cards = list(tr_prep.get("heads") or [])

                    ev_path_str = ""
                    if status == "OK" and evidence_dir is not None:
                        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{idx+1:02d}_{src}_{task.get('route')}_{task.get('date')}").strip("_")
                        ev_path_str = _capture_screenshot_png(ws, evidence_dir / f"{safe_id}.png", page_timeout=page_timeout, full_page=True)

                    page_ccy = detect_page_currency(info.get("text", ""), url=info.get("url", "") or active_url, explicit_hint=str(info.get("page_currency") or ""))
                    if not page_ccy and src == "Google Flights" and raw_cards:
                        yen_nums = [float(m.replace(",", "")) for m in re.findall(r"[¥￥]\s*([0-9][0-9,]{2,7})", "\n".join(raw_cards[:20]))]
                        if yen_nums:
                            page_ccy = "JPY" if sorted(yen_nums)[len(yen_nums) // 2] >= 15000.0 else "CNY"

                    dep_date, ret_date = _resolve_task_dates(task, active_url)
                    if status == "OK" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
                        # R2-P0-11: NEVER record DATE_RESOLUTION_FAILED as NO_FARE!
                        date_resolution_failed_count += 1
                        dr_rsn = f"Unable to resolve exact departure date from task ({task.get('date')!r}) or URL"
                        checks.append({
                            **task, "active_url": active_url, "fallback_used": fallback_used,
                            "status": "DATE_RESOLUTION_FAILED", "reason": dr_rsn, "cards_parsed": 0, "raw_cards_count": len(raw_cards),
                        })
                        coverage_rows.append({
                            "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                            "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                            "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used,
                            "status": "DATE_RESOLUTION_FAILED", "queried_at_utc": now_iso, "evidence": ev_path_str or active_url,
                            "error_detail": dr_rsn, "remediation": "Expand concrete per-date task URLs before verification.",
                        })
                        continue

                    eff_p_struct = "ROUND_TRIP" if (ret_date or str(task.get("trip_type") or "") == "ROUND_TRIP") else "ONE_WAY"
                    route_parts = [p.strip().upper() for p in re.split(r"<->|->|→|⇄", str(task.get("route") or "")) if p.strip()]
                    route_orig = route_parts[0] if route_parts else ""
                    route_dest = route_parts[-1] if len(route_parts) >= 2 else ""

                    parsed_cards: list[dict[str, Any]] = []
                    out_of_scope_cards: list[dict[str, Any]] = []
                    if status == "OK" and raw_cards and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
                        if src == "Google Flights":
                            raw_parsed_gf = parse_google_flights_cards(raw_cards, dep_date, page_ccy)
                            exp_dep_gf, exp_arr_gf = _gf_task_expected_endpoints(task)
                            for c_g in raw_parsed_gf:
                                dep_ok = (not exp_dep_gf) or (c_g["dep_iata"] in exp_dep_gf)
                                arr_ok = (not exp_arr_gf) or (c_g["arr_iata"] in exp_arr_gf)
                                if dep_ok and arr_ok:
                                    parsed_cards.append(c_g)
                                else:
                                    out_of_scope_cards.append(c_g)
                            dir_side_g = str(task.get("direction_side") or ("destinations" if task.get("destinations") else "origins"))
                            if starvation_followup and len(raw_cards) >= 295:
                                if dir_side_g == "destinations":
                                    batch_hubs = [str(d).strip().upper() for d in (task.get("destinations") or []) if len(str(d).strip()) == 3]
                                    if len(batch_hubs) > 1:
                                        for h_code in batch_hubs:
                                            cnt_h = sum(1 for c in parsed_cards if c["arr_iata"] == h_code)
                                            if cnt_h <= 10:
                                                starved_followups.append({
                                                    "hub": h_code, "date": dep_date, "ret_date": ret_date,
                                                    "direction_side": "destinations",
                                                    "gf_origin_tokens": list(task.get("gf_origin_tokens") or task.get("origins") or []),
                                                    "cabin": str(task.get("cabin") or plan_q.get("cabin") or "ECONOMY"),
                                                    "adults": int(task.get("adults") or plan_q.get("adults") or 1),
                                                    "batch_no": task.get("batch_no", 0), "count": cnt_h,
                                                })
                                else:
                                    batch_hubs = [str(o).strip().upper() for o in (task.get("origins") or []) if len(str(o).strip()) == 3]
                                    if len(batch_hubs) > 1:
                                        for h_code in batch_hubs:
                                            cnt_h = sum(1 for c in parsed_cards if c["dep_iata"] == h_code)
                                            if cnt_h <= 10:
                                                starved_followups.append({
                                                    "hub": h_code, "date": dep_date, "ret_date": ret_date,
                                                    "direction_side": "origins",
                                                    "gf_dest_tokens": list(task.get("gf_dest_tokens") or ([task.get("destination_query")] if task.get("destination_query") else [])),
                                                    "cabin": str(task.get("cabin") or plan_q.get("cabin") or "ECONOMY"),
                                                    "adults": int(task.get("adults") or plan_q.get("adults") or 1),
                                                    "batch_no": task.get("batch_no", 0), "count": cnt_h,
                                                })
                        else:
                            dir_side_t = str(task.get("direction_side") or "")
                            exp_hub = str(task.get("hub") or "").strip().upper()
                            anc_set = {str(a).strip().upper() for a in (task.get("anchor_iatas") or []) if len(str(a).strip()) == 3}
                            if not dir_side_t:
                                if exp_hub and exp_hub == route_dest and route_orig != exp_hub:
                                    dir_side_t = "destinations"
                                else:
                                    dir_side_t = "origins"
                            if dir_side_t == "destinations":
                                parsed_cards = parse_trip_com_cards(
                                    raw_cards, dep_date,
                                    expected_dep_iata="",
                                    allowed_dep_iatas=anc_set or None,
                                    allowed_arr_iatas={exp_hub} if len(exp_hub) == 3 else None,
                                    page_currency=page_ccy or "CNY",
                                )
                            else:
                                parsed_cards = parse_trip_com_cards(
                                    raw_cards, dep_date,
                                    expected_dep_iata=exp_hub if len(exp_hub) == 3 else (route_orig if len(route_orig) == 3 else ""),
                                    allowed_arr_iatas=anc_set or None,
                                    page_currency=page_ccy or "CNY",
                                )
                        for pc in parsed_cards:
                            pc["ret_date"] = ret_date
                            pc["trip_type"] = eff_p_struct
                            # P0-7: NEVER assign search-list active_url as booking_url!
                            pc["search_url"] = active_url
                            pc["booking_url"] = ""
                            pc["evidence_path"] = ev_path_str
                        parsed_cards = [pc for pc in parsed_cards if _card_passes_cutoffs(pc)]
                        captured_cards.extend(parsed_cards)
                        for oos in out_of_scope_cards:
                            oos["ret_date"] = ret_date
                            oos["trip_type"] = eff_p_struct
                            if _card_passes_cutoffs(oos):
                                unverified_browser_leads.append({
                                    "lead_id": f"br-oos-{len(unverified_browser_leads)+1:04d}-{oos['dep_iata'].lower()}-{oos['arr_iata'].lower()}-{dep_date.replace('-', '')}",
                                    "source": src, "trip_type": eff_p_struct,
                                    "dep_iata": oos["dep_iata"], "arr_iata": oos["arr_iata"],
                                    "dep_date": dep_date, "ret_date": ret_date,
                                    "dep_hm": oos["dep_hm"], "arr_hm": oos["arr_hm"], "arr_date": oos["arr_date"],
                                    "stops": oos.get("stops"), "via_iatas": list(oos.get("via_iatas") or []),
                                    "airline": oos.get("airline") or "", "carrier_code": oos.get("carrier_code") or "XX",
                                    "self_transfer": bool(oos.get("self_transfer")),
                                    "currency": oos["currency"], "price_orig": str(oos["price_orig"]),
                                    "checked_bag_included": oos.get("checked_bag"),
                                    "baggage_summary": oos.get("bag_note") or "",
                                    "search_url": active_url, "booking_url": "", "evidence_path": ev_path_str,
                                    "status": "OUT_OF_SCOPE_EXPANSION_LEAD",
                                    "reason": f"Card {oos['dep_iata']}->{oos['arr_iata']} outside requested task endpoints ({task.get('route') or ''})",
                                })

                    hint_text = str(info.get("card_text") or "").strip() or info.get("text", "")
                    hints = extract_fare_hints_from_text(hint_text, source=src, url=info.get("url", "") or active_url, page_currency=page_ccy) if status == "OK" else []
                    explicit_no_fare = bool(_EXPLICIT_NO_FARE_RE.search(info.get("text", "")))
                    check_status = status
                    check_reason = reason
                    if status == "OK" and parsed_cards:
                        cov_status = "PRICED"
                    elif status == "OK":
                        if raw_cards and not out_of_scope_cards and not explicit_no_fare:
                            check_status = "CARD_PARSE_FAILED"
                            cov_status = "CARD_PARSE_FAILED"
                            check_reason = f"Page had {len(raw_cards)} raw card(s) but 0 parsed (possible UI layout/time-format drift)."
                        elif hints and not raw_cards and not out_of_scope_cards and not explicit_no_fare:
                            cov_status = "PARSE_UNCONFIRMED"
                        else:
                            cov_status = "NO_FARE"
                    else:
                        cov_status = status
                    checks.append({
                        **task, "active_url": active_url, "fallback_used": fallback_used, "status": check_status,
                        "coverage_status": cov_status, "reason": check_reason,
                        "title": info.get("title") or "", "page_currency": page_ccy, "evidence_path": ev_path_str,
                        "cards_parsed": len(parsed_cards), "out_of_scope_cards": len(out_of_scope_cards),
                        "raw_cards_count": len(raw_cards), "trip_sort_tabs": trip_sorts, "fare_hints": hints[:5],
                    })
                    coverage_rows.append({
                        "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": eff_p_struct,
                        "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                        "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used,
                        "status": cov_status,
                        "queried_at_utc": now_iso, "evidence": ev_path_str or active_url, "error_detail": check_reason, "remediation": "",
                    })

            # Stage 1: Execute ALL Google Flights batches/targets FIRST
            _execute_stage_tasks(gf_stage_tasks, step_offset=0, total_n=len(tasks))

            # Stage 1b: Resolve ALL GF 300-card starved follow-ups BEFORE Trip.com starts, writing complete checks + coverage for EVERY outcome!
            if starved_followups:
                import search_engine as se

                seen_sf: set[tuple[str, str, str, str]] = set()
                for sf in starved_followups:
                    sf_dir = str(sf.get("direction_side") or "origins")
                    sf_ret = str(sf.get("ret_date") or "")
                    sf_dt_disp = f"{sf['date']}..{sf_ret}" if sf_ret else sf["date"]
                    sf_p_struct = "ROUND_TRIP" if sf_ret else "ONE_WAY"
                    sf_k = (sf_dir, sf["hub"], sf["date"], sf_ret)
                    if sf_k in seen_sf:
                        continue
                    seen_sf.add(sf_k)
                    if "Google Flights" in blocked_sources:
                        unexecuted_starved_followups.append({**sf, "reason": "SKIPPED_SOURCE_BLOCKED"})
                        checks.append({"kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"], "date": sf_dt_disp, "status": "SKIPPED_SOURCE_BLOCKED", "reason": "Google Flights hit CAPTCHA earlier"})
                        coverage_rows.append({
                            "unit_key": f"Google Flights|CDP|STARVED:{sf['hub']}|{sf_dt_disp}", "source": "Google Flights", "purchase_structure": sf_p_struct,
                            "dep_iata": sf["hub"], "dest_scope": sf["hub"], "date_cond": sf_dt_disp, "planned": 1, "attempted": 0,
                            "status": "SKIPPED_SOURCE_BLOCKED", "queried_at_utc": now_iso, "evidence": "", "error_detail": "Google Flights blocked earlier", "remediation": "Open solo URL manually.",
                        })
                        continue
                    if delay_max > 0:
                        time.sleep(max(1.5, float(delay_min)))
                    try:
                        if sf_dir == "destinations":
                            orig_toks = [t for t in (sf.get("gf_origin_tokens") or []) if str(t).strip()]
                            if not orig_toks:
                                unexecuted_starved_followups.append({**sf, "reason": "MISSING_ORIGIN_TOKENS"})
                                continue
                            legs_sf = [{"origin": orig_toks if len(orig_toks) > 1 else orig_toks[0], "destination": sf["hub"], "date": sf["date"]}]
                            if sf_ret:
                                legs_sf.append({"origin": sf["hub"], "destination": orig_toks if len(orig_toks) > 1 else orig_toks[0], "date": sf_ret})
                        else:
                            dest_toks = [t for t in (sf.get("gf_dest_tokens") or []) if str(t).strip()]
                            if not dest_toks:
                                unexecuted_starved_followups.append({**sf, "reason": "MISSING_DEST_TOKENS"})
                                continue
                            legs_sf = [{"origin": sf["hub"], "destination": dest_toks if len(dest_toks) > 1 else dest_toks[0], "date": sf["date"]}]
                            if sf_ret:
                                legs_sf.append({"origin": dest_toks if len(dest_toks) > 1 else dest_toks[0], "destination": sf["hub"], "date": sf_ret})
                        u_sf = se.build_google_flights_url(
                            legs_sf,
                            cabin=str(sf.get("cabin") or "ECONOMY"),
                            adults=int(sf.get("adults") or 1),
                            currency=None,
                            tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                        )
                    except Exception as exc_sf:
                        unexecuted_starved_followups.append({**sf, "reason": f"URL_BUILD_FAILED:{exc_sf}"})
                        continue
                    info_sf, st_sf, rsn_sf, sf_retries, _sf_navs = _navigate_with_transient_retry(ws, u_sf, settle=0.0 if delay_max <= 0 else 3.8, is_trip=False)
                    if st_sf == "BLOCKED_BY_CAPTCHA":
                        _record_captcha_block("Google Flights", u_sf, str(info_sf.get("url") or ""))
                        unexecuted_starved_followups.append({**sf, "url": u_sf, "landed_url": str(info_sf.get("url") or u_sf), "reason": st_sf})
                        checks.append({"kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"], "date": sf_dt_disp, "url": u_sf, "landed_url": str(info_sf.get("url") or u_sf), "status": st_sf, "reason": rsn_sf})
                        coverage_rows.append({
                            "unit_key": f"Google Flights|CDP|STARVED:{sf['hub']}|{sf_dt_disp}", "source": "Google Flights", "purchase_structure": sf_p_struct,
                            "dep_iata": sf["hub"], "dest_scope": sf["hub"], "date_cond": sf_dt_disp, "planned": 1, "attempted": 1 + sf_retries,
                            "status": st_sf, "queried_at_utc": now_iso, "evidence": u_sf, "error_detail": rsn_sf, "remediation": "Open URL manually without automation.",
                        })
                        continue
                    if st_sf != "OK":
                        unexecuted_starved_followups.append({**sf, "url": u_sf, "reason": st_sf, "error": rsn_sf})
                        checks.append({"kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"], "date": sf_dt_disp, "url": u_sf, "status": st_sf, "reason": rsn_sf, "retries": sf_retries})
                        coverage_rows.append({
                            "unit_key": f"Google Flights|CDP|STARVED:{sf['hub']}|{sf_dt_disp}", "source": "Google Flights", "purchase_structure": sf_p_struct,
                            "dep_iata": sf["hub"], "dest_scope": sf["hub"], "date_cond": sf_dt_disp, "planned": 1, "attempted": 1 + sf_retries,
                            "status": st_sf, "queried_at_utc": now_iso, "evidence": u_sf, "error_detail": rsn_sf, "remediation": "Re-verify starved solo hub manually.",
                        })
                        continue
                    raw_sf = list(info_sf.get("raw_cards") or []) if isinstance(info_sf.get("raw_cards"), list) else []
                    parsed_sf_cnt = 0
                    oos_sf_cnt = 0
                    if raw_sf:
                        ccy_sf = detect_page_currency(info_sf.get("text", ""), url=u_sf, explicit_hint=str(info_sf.get("page_currency") or "")) or "JPY"
                        if sf_dir == "destinations":
                            exp_dep_sf = _expand_iata_tokens_with_metros(sf.get("gf_origin_tokens") or [])
                            exp_arr_sf = {str(sf["hub"]).strip().upper()}
                        else:
                            exp_dep_sf = {str(sf["hub"]).strip().upper()}
                            exp_arr_sf = _expand_iata_tokens_with_metros(sf.get("gf_dest_tokens") or [])
                        for c_sf in parse_google_flights_cards(raw_sf, sf["date"], ccy_sf):
                            c_sf["ret_date"] = sf_ret
                            c_sf["trip_type"] = sf_p_struct
                            c_sf["search_url"] = u_sf
                            c_sf["booking_url"] = ""
                            c_sf["evidence_path"] = ""
                            if not _card_passes_cutoffs(c_sf):
                                continue
                            dep_ok_sf = (not exp_dep_sf) or (c_sf["dep_iata"] in exp_dep_sf)
                            arr_ok_sf = (not exp_arr_sf) or (c_sf["arr_iata"] in exp_arr_sf)
                            if dep_ok_sf and arr_ok_sf:
                                captured_cards.append(c_sf)
                                parsed_sf_cnt += 1
                            else:
                                oos_sf_cnt += 1
                                unverified_browser_leads.append({
                                    "lead_id": f"br-oos-sf-{len(unverified_browser_leads)+1:04d}-{c_sf['dep_iata'].lower()}-{c_sf['arr_iata'].lower()}-{sf['date'].replace('-', '')}",
                                    "source": "Google Flights", "trip_type": sf_p_struct,
                                    "dep_iata": c_sf["dep_iata"], "arr_iata": c_sf["arr_iata"],
                                    "dep_date": sf["date"], "ret_date": sf_ret,
                                    "dep_hm": c_sf["dep_hm"], "arr_hm": c_sf["arr_hm"], "arr_date": c_sf["arr_date"],
                                    "stops": c_sf.get("stops"), "via_iatas": list(c_sf.get("via_iatas") or []),
                                    "airline": c_sf.get("airline") or "", "carrier_code": c_sf.get("carrier_code") or "XX",
                                    "self_transfer": bool(c_sf.get("self_transfer")),
                                    "currency": c_sf["currency"], "price_orig": str(c_sf["price_orig"]),
                                    "checked_bag_included": c_sf.get("checked_bag"),
                                    "baggage_summary": c_sf.get("bag_note") or "",
                                    "search_url": u_sf, "booking_url": "", "evidence_path": "",
                                    "status": "OUT_OF_SCOPE_EXPANSION_LEAD",
                                    "reason": f"Starved follow-up card {c_sf['dep_iata']}->{c_sf['arr_iata']} outside requested hub {sf['hub']}",
                                })
                    sf_explicit_no_fare = bool(_EXPLICIT_NO_FARE_RE.search(info_sf.get("text", "")))
                    sf_chk_st = "OK"
                    sf_cov_st = "PRICED" if parsed_sf_cnt > 0 else "NO_FARE"
                    sf_chk_rsn = ""
                    if parsed_sf_cnt == 0 and raw_sf and oos_sf_cnt == 0 and not sf_explicit_no_fare:
                        sf_chk_st = "CARD_PARSE_FAILED"
                        sf_cov_st = "CARD_PARSE_FAILED"
                        sf_chk_rsn = f"Starved follow-up page had {len(raw_sf)} raw card(s) but 0 parsed."
                    checks.append({
                        "kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"],
                        "date": sf_dt_disp, "url": u_sf, "status": sf_chk_st, "reason": sf_chk_rsn,
                        "cards_parsed": parsed_sf_cnt, "out_of_scope_cards": oos_sf_cnt, "raw_cards_count": len(raw_sf),
                    })
                    coverage_rows.append({
                        "unit_key": f"Google Flights|CDP|STARVED:{sf['hub']}|{sf_dt_disp}", "source": "Google Flights", "purchase_structure": sf_p_struct,
                        "dep_iata": sf["hub"], "dest_scope": sf["hub"], "date_cond": sf_dt_disp, "planned": 1, "attempted": 1 + sf_retries,
                        "status": sf_cov_st,
                        "queried_at_utc": now_iso, "evidence": u_sf, "error_detail": sf_chk_rsn, "remediation": "",
                    })

            # Stage 2 (R1 Post-GF Targeted Trip.com): respect search_mode (browser_only keeps Rule A scope!), preserve stops/via/RT/fx_snapshot!
            trip_enabled_by_sources = (not sources) or ("trip_com" in {_norm_src_token(s) for s in sources})
            remaining_trip_budget = max(0, int(max_items) - len(gf_stage_tasks))
            plan_search_mode = str(plan.get("search_mode") or plan_q.get("search_mode") or ("browser_only" if isinstance(plan.get("stage2_deep_dive"), dict) else "hybrid")).strip().lower()
            if trip_enabled_by_sources and remaining_trip_budget > 0 and (trip_stage_tasks or (scope in ("trip", "all") and plan_q and plan_search_mode != "browser_only")):
                import search_engine as se

                final_trip_tasks: list[dict[str, Any]] = []
                q_origs_p = list(plan_q.get("base_origins") or plan_q.get("origins") or [])
                q_dests_p = list(plan_q.get("base_destinations") or plan_q.get("destinations") or [])
                is_regional_q = (len(q_origs_p) > 12 or len(q_dests_p) > 12) and bool(plan_q.get("departure_date"))
                if is_regional_q and scope in ("trip", "all") and plan_search_mode != "browser_only":
                    gf_synth_its: list[dict[str, Any]] = []
                    for c_gf in captured_cards:
                        if c_gf.get("source") != "Google Flights":
                            continue
                        n_st_g = max(0, int(c_gf.get("stops") or 0))
                        vias_g = [str(v).upper() for v in (c_gf.get("via_iatas") or []) if len(str(v).strip()) == 3]
                        # Preserve real stops count so max_stops=0 is NEVER fooled by flattened 1-segment synthetic cards!
                        if n_st_g == 0:
                            out_segs_g = [{
                                "dep_iata": c_gf["dep_iata"], "arr_iata": c_gf["arr_iata"],
                                "dep_local": f"{c_gf['dep_date']}T{c_gf['dep_hm']}:00",
                                "arr_local": f"{c_gf['arr_date']}T{c_gf['arr_hm']}:00",
                            }]
                        else:
                            chain_g = [c_gf["dep_iata"]] + [vias_g[k] if k < len(vias_g) else f"X{k+1}X" for k in range(n_st_g)] + [c_gf["arr_iata"]]
                            out_segs_g = [
                                {
                                    "dep_iata": chain_g[k], "arr_iata": chain_g[k + 1],
                                    "dep_local": f"{c_gf['dep_date']}T{c_gf['dep_hm']}:00",
                                    "arr_local": f"{c_gf['arr_date']}T{c_gf['arr_hm']}:00",
                                }
                                for k in range(len(chain_g) - 1)
                            ]
                        legs_g_s: list[dict[str, Any]] = [{"leg_id": "out", "segments": out_segs_g}]
                        if c_gf.get("ret_date"):
                            # #22: NEVER fabricate return 10:00/22:00 timestamps! Leave return arr_local empty so arrive_before cutoff isn't falsely triggered.
                            legs_g_s.append({"leg_id": "in", "segments": [{
                                "dep_iata": c_gf["arr_iata"], "arr_iata": c_gf["dep_iata"],
                                "dep_local": str(c_gf["ret_date"])[:10], "arr_local": "",
                                "return_time_unknown": True,
                            }]})
                        gf_synth_its.append({
                            "legs": legs_g_s,
                            "tickets": [{"seller": "Google Flights", "currency": c_gf["currency"], "price_orig": c_gf["price_orig"]}],
                        })
                    synth_base: dict[str, Any] = {"query": plan_q, "itineraries": list(base_itineraries or []), "browser_verification_plan": plan}
                    if isinstance(plan.get("fx_snapshot"), dict) and plan["fx_snapshot"]:
                        synth_base["fx_snapshot"] = plan["fx_snapshot"]
                    dyn_shortlist = se.build_post_gf_trip_shortlist(
                        synth_base,
                        [{"itineraries": gf_synth_its}],
                        max_hubs=se.TRIP_COM_MAX_HUBS,
                        max_views=effective_max_trip_views,
                    )
                    allowed_hubs_dyn = [str(row.get("hub") or "").strip().upper() for row in (dyn_shortlist.get("trip_com_schedule") or []) if row.get("hub")]
                    allowed_hub_set = set(allowed_hubs_dyn)
                    seen_u_tr2: set[str] = set()
                    for t_tg in trip_stage_tasks:
                        if t_tg.get("kind") != "TRIP_COM_TARGET":
                            continue
                        h_tg = str(t_tg.get("hub") or "").strip().upper()
                        if not h_tg:
                            h_tg, _, _ = _infer_route_hub_and_dir(
                                str(t_tg.get("route") or ""), plan_q, leg_hint=str(t_tg.get("leg") or ""), url=str(t_tg.get("url") or ""),
                                explicit_direction_side=str(t_tg.get("direction_side") or ""),
                            )
                            t_tg["hub"] = h_tg
                        # Never let blank-hub targets silently bypass the <=20 hub / non-LCC shortlist!
                        if not h_tg or h_tg not in allowed_hub_set:
                            continue
                        u_tg = str(t_tg.get("url") or "").strip()
                        if u_tg and u_tg not in seen_u_tr2:
                            seen_u_tr2.add(u_tg)
                            final_trip_tasks.append(t_tg)
                    for dyn_t in collect_plan_tasks(dyn_shortlist, scope="trip", max_items=100000, sources=["trip_com"]):
                        u_dt = str(dyn_t.get("url") or "").strip()
                        if u_dt and u_dt not in seen_u_tr2:
                            seen_u_tr2.add(u_dt)
                            final_trip_tasks.append(dyn_t)
                    # P1-DualCompare: Also preserve distinct Rule A deep-dive Trip.com tasks when dual_compare is active (within <=20 hubs cap)
                    if plan_search_mode == "dual_compare":
                        dyn_hubs_used = set(allowed_hub_set)
                        for t_ra in trip_stage_tasks:
                            if not str(t_ra.get("itinerary_id") or "").startswith("trip-deep-"):
                                continue
                            u_ra = str(t_ra.get("url") or "").strip()
                            if not u_ra or u_ra in seen_u_tr2:
                                continue
                            h_ra = str(t_ra.get("hub") or "").strip().upper()
                            if h_ra and h_ra not in dyn_hubs_used:
                                if len(dyn_hubs_used) >= se.TRIP_COM_MAX_HUBS:
                                    unexecuted_tasks.append({
                                        "kind": t_ra.get("kind"), "source": "Trip.com", "route": t_ra.get("route"),
                                        "date": t_ra.get("date"), "url": u_ra, "reason": "OVER_20_HUB_CAP",
                                    })
                                    continue
                                dyn_hubs_used.add(h_ra)
                            seen_u_tr2.add(u_ra)
                            final_trip_tasks.append(t_ra)
                else:
                    # Rule A browser_only OR non-regional plan: seed obs_hub_cny from BOTH base_itineraries and captured_cards, strictly enforce <=20 hubs!
                    obs_hub_cny: dict[str, float] = {}
                    for b_it in (base_itineraries or []):
                        if not isinstance(b_it, dict):
                            continue
                        b_tks = [t for t in (b_it.get("tickets") or []) if isinstance(t, dict)]
                        b_tot = 0.0
                        ok_b = bool(b_tks)
                        for bt in b_tks:
                            try:
                                bc = str(bt.get("currency") or "").strip().upper()
                                bp = float(str(bt.get("price_orig") or 0).replace(",", ""))
                                if not bc or bp <= 0:
                                    ok_b = False
                                    break
                                b_tot += bp * _APPROX_TO_CNY.get(bc, 7.25)
                            except Exception:
                                ok_b = False
                                break
                        if ok_b and b_tot > 0:
                            b_segs = [s for lg in (b_it.get("legs") or []) for s in (lg.get("segments") or [])]
                            if b_segs:
                                for ap_k in (str(b_segs[0].get("dep_iata") or "").upper(), str(b_segs[-1].get("arr_iata") or "").upper()):
                                    if ap_k and (ap_k not in obs_hub_cny or b_tot < obs_hub_cny[ap_k]):
                                        obs_hub_cny[ap_k] = b_tot
                    for c_obs in captured_cards:
                        c_est = float(c_obs.get("price_orig") or 0) * _APPROX_TO_CNY.get(str(c_obs.get("currency") or "CNY").upper(), 7.25)
                        if c_est > 0:
                            for ap_k in (str(c_obs.get("dep_iata") or "").upper(), str(c_obs.get("arr_iata") or "").upper()):
                                if ap_k and (ap_k not in obs_hub_cny or c_est < obs_hub_cny[ap_k]):
                                    obs_hub_cny[ap_k] = c_est
                    if obs_hub_cny:
                        trip_stage_tasks.sort(
                            key=lambda t: (
                                0 if t.get("kind") == "TRIP_COM_TARGET" else 1,
                                obs_hub_cny.get(str(t.get("hub") or "").upper(), 999999.0),
                            )
                        )
                    seen_tr_hubs: list[str] = []
                    for t_tr in trip_stage_tasks:
                        h_tr = str(t_tr.get("hub") or "").strip().upper()
                        if not h_tr:
                            h_tr, _, _ = _infer_route_hub_and_dir(
                                str(t_tr.get("route") or ""), plan_q, leg_hint=str(t_tr.get("leg") or ""), url=str(t_tr.get("url") or ""),
                                explicit_direction_side=str(t_tr.get("direction_side") or ""),
                            )
                            t_tr["hub"] = h_tr
                        # Blank-hub target counts as its own slot key so it can NEVER bypass <=20 hub budget!
                        slot_key = h_tr or f"URL:{str(t_tr.get('url') or '')[:48]}"
                        if slot_key not in seen_tr_hubs:
                            if len(seen_tr_hubs) >= se.TRIP_COM_MAX_HUBS:
                                unexecuted_tasks.append({
                                    "kind": t_tr.get("kind"), "source": "Trip.com", "route": t_tr.get("route"),
                                    "date": t_tr.get("date"), "url": t_tr.get("url"), "reason": "OVER_20_HUB_CAP",
                                })
                                continue
                            seen_tr_hubs.append(slot_key)
                        final_trip_tasks.append(t_tr)
                total_dyn_trip_avail = len(final_trip_tasks)
                if len(final_trip_tasks) > remaining_trip_budget:
                    for tr_ov in final_trip_tasks[remaining_trip_budget:]:
                        unexecuted_tasks.append({
                            "kind": tr_ov.get("kind"), "source": "Trip.com", "route": tr_ov.get("route"),
                            "date": tr_ov.get("date"), "url": tr_ov.get("url"), "reason": "TRUNCATED_BY_MAX_ITEMS",
                        })
                    final_trip_tasks = final_trip_tasks[:remaining_trip_budget]
                # P1-Coverage: Recompute effective planned/available counts after dynamic Stage 2 replacement!
                effective_tasks_planned = len(gf_stage_tasks) + len(final_trip_tasks)
                effective_tasks_available = max(
                    effective_tasks_planned,
                    (len(all_matching_tasks) - len(trip_stage_tasks)) + total_dyn_trip_avail,
                )
                _execute_stage_tasks(final_trip_tasks, step_offset=len(gf_stage_tasks), total_n=effective_tasks_planned)

            # P1-Dedup: Include carrier, airline, flight_no, stops, via_iatas, self_transfer, and baggage flags in card dedup key!
            seen_card_dedup: set[tuple[Any, ...]] = set()
            for idx_c, c in enumerate(captured_cards, 1):
                c_ret = str(c.get("ret_date") or "")
                dk = (
                    c["source"],
                    c["dep_iata"],
                    c["arr_iata"],
                    c["dep_date"],
                    c_ret,
                    c["dep_hm"],
                    c["arr_hm"],
                    c["arr_date"],
                    str(c.get("carrier_code") or "").strip().upper(),
                    str(c.get("airline") or "").strip().lower(),
                    str(c.get("flight_no") or "").strip().upper(),
                    c.get("stops"),
                    tuple(str(v).strip().upper() for v in (c.get("via_iatas") or [])),
                    bool(c.get("self_transfer")),
                    c.get("checked_bag"),
                    c["currency"],
                    round(float(c["price_orig"]), 2),
                )
                if dk in seen_card_dedup:
                    continue
                seen_card_dedup.add(dk)
                est_cny = float(c["price_orig"]) * _APPROX_TO_CNY.get(c["currency"], 7.25)
                matched_it = match_card_to_base(c, base_index, airports=airports) if base_itineraries else None
                tk_bag_fields: dict[str, Any] = {"baggage_summary": c["bag_note"]}
                if isinstance(c.get("checked_bag"), bool):
                    tk_bag_fields["checked_bag_included"] = c["checked_bag"]
                    tk_bag_fields["checked_baggage_included"] = c["checked_bag"]
                c_search_u = str(c.get("search_url") or "")
                c_book_u = str(c.get("booking_url") or "")
                if _is_search_list_url(c_book_u):
                    c_search_u = c_search_u or c_book_u
                    c_book_u = ""
                if matched_it is not None:
                    m_id = str(matched_it.get("itinerary_id") or "")
                    if m_id and (m_id not in matched_peer_cny_by_base_id or est_cny < matched_peer_cny_by_base_id[m_id]):
                        matched_peer_cny_by_base_id[m_id] = est_cny
                    # P0-12: NEVER erase self_transfer=True or coerce Separate tickets into SINGLE!
                    eff_self_m = bool(c.get("self_transfer")) or bool(matched_it.get("self_transfer"))
                    m_ps = str(matched_it.get("purchase_structure") or "").strip().upper()
                    if eff_self_m and (not m_ps or m_ps == "SINGLE"):
                        m_ps = "DIY2"
                    elif not m_ps:
                        m_ps = "SINGLE"
                    extra_itineraries.append({
                        "itinerary_id": f"br-match-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                        "dep_date": c["dep_date"], **({"return_date": c_ret} if c_ret else {}),
                        "dep_iata": c["dep_iata"], "arr_iata": c["arr_iata"],
                        "purchase_structure": m_ps,
                        **({"self_transfer": True} if eff_self_m else {}),
                        "legs": json.loads(json.dumps(matched_it["legs"], ensure_ascii=False)),
                        "tickets": [{
                            "seller": c["source"], "seller_type": "METASEARCH" if c["source"] == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            **tk_bag_fields,
                            "search_url": c_search_u,
                            "booking_url": c_book_u,
                            "evidence_path": c.get("evidence_path") or "",
                        }],
                    })
                elif discover_new_max_cny is None or est_cny <= float(discover_new_max_cny):
                    # R2-P0-13 + P0-11 + P0-12: NEVER fabricate synthetic layover airports/times, unknown-stop nonstops, or 1-leg RT into ranked REFRESHED itineraries!
                    is_rt_card = bool(c_ret) or (str(c.get("trip_type") or "") == "ROUND_TRIP")
                    stops_unknown = c.get("stops") is None or bool(c.get("stops_unconfirmed"))
                    if stops_unknown or int(c.get("stops") or 0) >= 1 or is_rt_card or bool(c.get("self_transfer")):
                        if is_rt_card:
                            lead_rsn = "Unmatched round-trip card needs return-leg physical verification"
                        elif stops_unknown:
                            lead_rsn = "Unmatched card lacks confirmed nonstop/stops structure"
                        elif bool(c.get("self_transfer")):
                            lead_rsn = "Separate-tickets / self-transfer discovery needs split-ticket schedule verification"
                        else:
                            lead_rsn = "Unmatched multi-stop card lacks verified intermediate transfer schedule/flight numbers"
                        unverified_browser_leads.append({
                            "lead_id": f"br-lead-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['arr_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                            "source": c["source"],
                            "trip_type": "ROUND_TRIP" if is_rt_card else "ONE_WAY",
                            "dep_iata": c["dep_iata"], "arr_iata": c["arr_iata"],
                            "dep_date": c["dep_date"], "ret_date": c_ret,
                            "dep_hm": c["dep_hm"], "arr_hm": c["arr_hm"], "arr_date": c["arr_date"],
                            "stops": c.get("stops"),
                            "via_iatas": list(c.get("via_iatas") or []),
                            "airline": c.get("airline") or "", "carrier_code": c.get("carrier_code") or "XX",
                            "flight_no": c.get("flight_no") or "",
                            "self_transfer": bool(c.get("self_transfer")),
                            "purchase_structure": "DIY2" if c.get("self_transfer") else "UNKNOWN",
                            "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            "checked_bag_included": c.get("checked_bag"),
                            "baggage_summary": c["bag_note"],
                            "search_url": c_search_u, "booking_url": c_book_u, "evidence_path": c.get("evidence_path") or "",
                            "status": "NEEDS_PHYSICAL_SCHEDULE_VERIFY",
                            "reason": lead_rsn,
                        })
                        continue
                    segs_new = build_browser_discovered_segments(c, airports=airports)
                    if not segs_new:
                        continue
                    clean_al = str(c.get("airline") or "").strip()
                    if len(clean_al) < 2 or clean_al == "Airline" or re.fullmatch(r"[\s–\-—·•|/+0-9,.:]+", clean_al):
                        clean_al = ""
                    new_seller_lbl = f"{c['source']} ({clean_al})" if clean_al else c["source"]
                    new_it: dict[str, Any] = {
                        "itinerary_id": f"br-new-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                        "dep_date": c["dep_date"], "dep_iata": c["dep_iata"], "arr_iata": c["arr_iata"],
                        "purchase_structure": "DIY2" if c["self_transfer"] else "SINGLE",
                        "self_transfer": bool(c["self_transfer"]),
                        "legs": [{"segments": segs_new}],
                        "note": f"Browser discovery ({new_seller_lbl} · Nonstop)",
                        "tickets": [{
                            "seller": new_seller_lbl, "seller_type": "METASEARCH" if c["source"] == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            **tk_bag_fields,
                            "search_url": c_search_u,
                            "booking_url": c_book_u,
                            "evidence_path": c.get("evidence_path") or "",
                        }],
                    }
                    extra_itineraries.append(new_it)
                else:
                    filtered_by_budget_count += 1

            # Stage 3 (L3 Checkout Verification): Combine base + discoveries that have real non-search-list booking deeplinks!
            l3_pool_raw = list(base_itineraries or []) + [
                it_x for it_x in extra_itineraries
                if str(it_x.get("itinerary_id") or "").startswith("br-new-")
                and any(
                    str(tk.get("booking_url") or "").strip() and not _is_search_list_url(str(tk.get("booking_url") or ""))
                    for tk in (it_x.get("tickets") or [])
                    if isinstance(tk, dict)
                )
            ]
            if verify_l3 and l3_pool_raw and int(max_l3) > 0:
                def _ticket_est_cny(tk_x: dict[str, Any]) -> float:
                    try:
                        p0 = float(str(tk_x.get("price_orig") or 0).replace(",", ""))
                        mf0 = float(str(tk_x.get("mandatory_fee_orig") or 0).replace(",", "")) if tk_x.get("mandatory_fee_orig") is not None else 0.0
                        return (p0 + mf0) * _APPROX_TO_CNY.get(str(tk_x.get("currency") or "CNY").strip().upper(), 7.25)
                    except Exception:
                        return 999999.0

                def _base_est_cny(it_b: dict[str, Any]) -> float:
                    tot = 0.0
                    for tk in it_b.get("tickets") or []:
                        v_t = _ticket_est_cny(tk)
                        if v_t >= 999999.0:
                            return 999999.0
                        tot += v_t
                    return tot if tot > 0 else 999999.0

                def _l3_source_priority(it_b: dict[str, Any]) -> int:
                    """R1/R2 L3 order: 0=DIRECT_AIRLINE, 1=Kiwi, 2=Other OTA/Metasearch, 3=Trip.com."""
                    best_p = 3
                    for tk in it_b.get("tickets") or []:
                        if not isinstance(tk, dict):
                            continue
                        st_u = str(tk.get("seller_type") or "").strip().upper()
                        sl_l = str(tk.get("seller") or "").lower()
                        u_l = str(tk.get("booking_url") or "").lower()
                        if st_u in ("DIRECT_AIRLINE", "AIRLINE", "AIRLINE_DIRECT"):
                            best_p = min(best_p, 0)
                        elif "kiwi" in sl_l or "kiwi.com" in u_l:
                            best_p = min(best_p, 1)
                        elif "trip.com" in sl_l or "trip.com" in u_l:
                            best_p = min(best_p, 3)
                        else:
                            best_p = min(best_p, 2)
                    return best_p

                def _passes_both_cutoffs(it_b: dict[str, Any]) -> bool:
                    lgs_b = it_b.get("legs") or []
                    if not lgs_b:
                        return True
                    if dep_cutoff_utc_cdp is not None:
                        try:
                            s0_b = (lgs_b[0].get("segments") or [{}])[0]
                            dl_b = str(s0_b.get("dep_local") or "").strip()
                            if dl_b:
                                da_b = str(s0_b.get("dep_iata") or "").strip().upper()
                                dtz_b = s0_b.get("dep_tz") or ((airports.get(da_b) or {}).get("tz") if da_b else None) or dep_after_tz_cdp
                                if parse_dt_to_utc(dl_b, dtz_b) < dep_cutoff_utc_cdp:
                                    return False
                        except Exception:
                            pass
                    if arr_cutoff_utc_cdp is not None:
                        try:
                            s_last_b = (lgs_b[-1].get("segments") or [{}])[-1]
                            al_b = str(s_last_b.get("arr_local") or "").strip()
                            if al_b:
                                aa_b = str(s_last_b.get("arr_iata") or "").strip().upper()
                                atz_b = s_last_b.get("arr_tz") or ((airports.get(aa_b) or {}).get("tz") if aa_b else None) or arr_before_tz_cdp
                                if parse_dt_to_utc(al_b, atz_b) >= arr_cutoff_utc_cdp:
                                    return False
                        except Exception:
                            pass
                    return True

                pool_eligible = [it_b for it_b in l3_pool_raw if _passes_both_cutoffs(it_b)]
                pool_eligible.sort(key=lambda it_x: (_l3_source_priority(it_x), _base_est_cny(it_x)))
                l3_cands: list[tuple[dict[str, Any], str]] = []
                seen_l3_it: set[str] = set()
                # Priority 1: >45% cross-source outliers first
                for it_b in sorted(pool_eligible, key=_base_est_cny):
                    iid_b = str(it_b.get("itinerary_id") or "")
                    peer_cny = matched_peer_cny_by_base_id.get(iid_b)
                    b_cny = _base_est_cny(it_b)
                    tks_b = it_b.get("tickets") or []
                    has_any_u = any(str(tk.get("booking_url") or "").strip() for tk in tks_b if isinstance(tk, dict))
                    if has_any_u and iid_b not in seen_l3_it and peer_cny and peer_cny > 0 and (peer_cny - b_cny) >= 1500.0 and ((peer_cny - b_cny) / peer_cny) > 0.45:
                        seen_l3_it.add(iid_b)
                        l3_cands.append((it_b, "OUTLIER_GT_45PCT"))
                # Priority 2: Airline Direct -> Kiwi -> Other -> Trip.com sorted by lowest CNY
                for it_b in pool_eligible:
                    iid_b = str(it_b.get("itinerary_id") or "")
                    tks_b = it_b.get("tickets") or []
                    has_any_u = any(str(tk.get("booking_url") or "").strip() for tk in tks_b if isinstance(tk, dict))
                    if has_any_u and iid_b not in seen_l3_it:
                        seen_l3_it.add(iid_b)
                        l3_cands.append((it_b, "TOP_LOWEST"))

                confirmed_hc_flights: set[tuple[str, str]] = set()
                hc_dest_map: dict[tuple[str, str], str] = {}
                l3_verified_base_ids: set[str] = set()
                last_l3_host_time: dict[str, float] = {}
                l3_pages_opened = 0
                l3_page_budget = int(max_l3)
                req_bags_query = int(plan_q.get("checked_bags") or 0)

                for l3_i, (it_b, trig_reason) in enumerate(l3_cands, 1):
                    if l3_pages_opened >= l3_page_budget:
                        unexecuted_l3_tasks.append({
                            "itinerary_id": it_b.get("itinerary_id"), "trigger": trig_reason,
                            "reason": f"L3_PAGE_BUDGET_REACHED({l3_page_budget})",
                        })
                        continue
                    orig_tks = [json.loads(json.dumps(tk, ensure_ascii=False)) for tk in (it_b.get("tickets") or []) if isinstance(tk, dict)]
                    if not orig_tks:
                        continue
                    legs_l3 = json.loads(json.dumps(it_b["legs"], ensure_ascii=False))
                    segs_b = [s for leg in legs_l3 for s in (leg.get("segments") or [])]
                    fns = "_".join(str(s.get("operating_flight_no") or s.get("flight_no") or "") for s in segs_b)[:28]

                    # Map each ticket index -> its exact owned segment indices for ticket-scoped Hidden-City & baggage_recheck_required!
                    tk_seg_map: list[list[int]] = []
                    try:
                        tk_seg_map, is_tk_auth = assign_segments_to_tickets(legs_l3, orig_tks, return_authoritative=True)
                        if not is_tk_auth and len(orig_tks) > 1:
                            tk_seg_map = []
                    except Exception:
                        tk_seg_map = []

                    updated_tks: list[dict[str, Any]] = []
                    any_tk_verified = False
                    any_hc_it = bool(it_b.get("hidden_city"))
                    recheck_seg_indices: set[int] = set()

                    for tk_idx, tk_orig in enumerate(orig_tks):
                        u_tk = str(tk_orig.get("booking_url") or "").strip()
                        if not u_tk:
                            updated_tks.append(tk_orig)
                            continue
                        # P0-7: NEVER allow search-list URLs into L3 checkout verification!
                        if _is_search_list_url(u_tk):
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "REJECTED_SEARCH_LIST_PAGE",
                                "reason": "Booking URL points to a search-list page rather than a checkout/booking deeplink.",
                                "evidence_path": "",
                            })
                            unexecuted_l3_tasks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx,
                                "booking_url": u_tk, "reason": "REJECTED_SEARCH_LIST_PAGE",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        l3_src = _source_key_for_url(u_tk, str(tk_orig.get("seller") or ""))
                        if l3_pages_opened >= l3_page_budget:
                            unexecuted_l3_tasks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx,
                                "booking_url": u_tk, "reason": f"L3_PAGE_BUDGET_REACHED({l3_page_budget})",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        blk_l3 = _source_is_blocked(str(tk_orig.get("seller") or l3_src), u_tk)
                        if blk_l3:
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "SKIPPED_SOURCE_BLOCKED",
                                "reason": f"{blk_l3} hit CAPTCHA/block earlier (strict unified halt)", "evidence_path": "",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        l3_login_hit = _is_login_blocked(u_tk)
                        if l3_login_hit:
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "SKIPPED_HOST_LOGIN_WALL",
                                "reason": f"POS {l3_login_hit} hit LOGIN_WALL earlier (POS-scoped halt)", "evidence_path": "",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        if l3_src == "Trip.com" and trip_queries_run > trip_l3_decouple_limit:
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "SKIPPED_TRIP_L3_DECOUPLED",
                                "reason": f"Trip.com L1/L2 queries ({trip_queries_run}) exceeded {trip_l3_decouple_limit}; use fresh/cooled session for L3.",
                                "evidence_path": "",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        if delay_max > 0:
                            # Same-airline/domain >=8-10s cooldown to avoid Akamai WAF bursts
                            if l3_src in last_l3_host_time:
                                elapsed = time.monotonic() - last_l3_host_time[l3_src]
                                need_cd = random.uniform(8.0, 10.0)
                                if elapsed < need_cd:
                                    time.sleep(need_cd - elapsed)
                            else:
                                time.sleep(max(1.5, float(delay_min)))
                        # #25: Atomically cap L3 retry attempts to remaining page budget and track Trip.com L3 navigations!
                        rem_l3_budget = max(1, l3_page_budget - l3_pages_opened)
                        info_l3, st_l3, rsn_l3, _l3_retries, l3_navs_made = _navigate_with_transient_retry(
                            ws, u_tk, settle=0.0 if delay_max <= 0 else 5.0,
                            is_trip=(l3_src == "Trip.com"), max_attempts=min(2, rem_l3_budget),
                        )
                        l3_pages_opened += l3_navs_made
                        last_l3_host_time[l3_src] = time.monotonic()
                        landed_url_l3 = str(info_l3.get("url") or u_tk)
                        if st_l3 == "BLOCKED_BY_CAPTCHA":
                            _record_captcha_block(l3_src, u_tk, landed_url_l3)
                        elif st_l3 == "LOGIN_WALL":
                            _record_login_wall(u_tk, landed_url_l3)

                        # R2-P1-29b: Parse checkout text & risks ONLY when st_l3 == "OK"!
                        if st_l3 != "OK":
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "landed_url": landed_url_l3,
                                "status": st_l3, "reason": rsn_l3, "evidence_path": "",
                            })
                            updated_tks.append(tk_orig)
                            continue

                        # P0-7: Refuse upgrade if booking URL redirected onto a search-list page!
                        if _is_search_list_url(landed_url_l3):
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "landed_url": landed_url_l3,
                                "status": "REJECTED_SEARCH_LIST_PAGE",
                                "reason": "Landed page is a search-list URL rather than a checkout/booking page.",
                                "evidence_path": "",
                            })
                            unexecuted_l3_tasks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx,
                                "booking_url": u_tk, "landed_url": landed_url_l3, "reason": "REJECTED_SEARCH_LIST_PAGE",
                            })
                            updated_tks.append(tk_orig)
                            continue

                        tk_base_cny = _ticket_est_cny(tk_orig)
                        l3_page_ccy = detect_page_currency(info_l3.get("text") or "", url=landed_url_l3, explicit_hint=str(info_l3.get("page_currency") or ""))
                        parsed_l3 = inspect_l3_checkout_text(
                            info_l3.get("text") or "",
                            base_price_cny=tk_base_cny if tk_base_cny < 900000 else 0.0,
                            page_currency=l3_page_ccy,
                        )
                        shot_l3 = ""
                        if evidence_dir is not None:
                            safe_l3 = re.sub(r"[^A-Za-z0-9_-]+", "_", f"l3_{l3_i:02d}_t{tk_idx+1}_{it_b.get('itinerary_id', 'it')}_{fns}").strip("_")
                            shot_l3 = _capture_screenshot_png(ws, evidence_dir / f"{safe_l3}.png", page_timeout=page_timeout, full_page=True)

                        l3_val = parsed_l3.get("l3_price_orig")
                        l3_ccy = str(parsed_l3.get("l3_currency") or "").strip().upper()
                        # P1-3: If L3 page loaded but failed to confirm a valid taxes-included adult flight price, record non-OK status so run marks PARTIAL!
                        eff_l3_st = st_l3 if (l3_val is not None and l3_ccy) else "PRICE_NOT_CONFIRMED"
                        eff_l3_rsn = rsn_l3 if eff_l3_st == "OK" else "L3 checkout page lacked a confirmed taxes-included standard adult flight total."
                        l3_checks.append({
                            "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                            "flights": fns, "booking_url": u_tk, "landed_url": landed_url_l3,
                            "status": eff_l3_st, "reason": eff_l3_rsn, "evidence_path": shot_l3, **parsed_l3,
                        })
                        if eff_l3_st != "OK":
                            unexecuted_l3_tasks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx,
                                "booking_url": u_tk, "landed_url": landed_url_l3, "reason": eff_l3_st,
                            })

                        # Ticket-scoped segment ownership for Hidden-City & baggage_recheck_required
                        owned_seg_idxs = (
                            tk_seg_map[tk_idx]
                            if (tk_seg_map and tk_idx < len(tk_seg_map) and tk_seg_map[tk_idx])
                            else (list(range(len(segs_b))) if len(orig_tks) == 1 else [])
                        )
                        if parsed_l3["hidden_city"] and "kiwi" in str(tk_orig.get("seller") or "").lower():
                            any_hc_it = True
                            for s_i in owned_seg_idxs:
                                if 0 <= s_i < len(segs_b):
                                    s_b = segs_b[s_i]
                                    fno_b = re.sub(r"[^A-Z0-9]", "", str(s_b.get("operating_flight_no") or s_b.get("flight_no") or "").upper())
                                    dd_b = str(s_b.get("dep_local") or "")[:10]
                                    if fno_b and dd_b:
                                        confirmed_hc_flights.add((fno_b, dd_b))
                                        if parsed_l3["hidden_city_final_dest"]:
                                            hc_dest_map[(fno_b, dd_b)] = parsed_l3["hidden_city_final_dest"]

                        if l3_val is not None and l3_ccy:
                            any_tk_verified = True
                            if parsed_l3["hidden_city"]:
                                any_hc_it = True
                            if parsed_l3["self_transfer_recheck"]:
                                if len(owned_seg_idxs) >= 2:
                                    recheck_seg_indices.update(owned_seg_idxs[:-1])
                                elif len(owned_seg_idxs) == 1:
                                    recheck_seg_indices.add(owned_seg_idxs[0])
                            bag_parts: list[str] = []
                            bag_exp = parsed_l3.get("l3_checked_bag_explicit")
                            l3_bag_txt = str(parsed_l3.get("l3_baggage_summary") or "").strip()
                            if parsed_l3["hidden_city"]:
                                dn = f"->{parsed_l3['hidden_city_final_dest']}" if parsed_l3["hidden_city_final_dest"] else ""
                                bag_parts.append(f"⚠甩尾弃程票(Hidden-City{dn}·严禁托运行李/仅限随身个人小包)")
                            elif parsed_l3["no_cabin_or_checked_bag"]:
                                bag_parts.append("无免费托运及标准登机箱(仅个人小包)")
                            elif l3_bag_txt:
                                bag_parts.append(l3_bag_txt)
                            else:
                                bag_parts.append(str(tk_orig.get("baggage_summary") or "Carry-on (L3 verified)"))
                            if parsed_l3["self_transfer_recheck"]:
                                bag_parts.append("中转自转需重新值机/托运")
                            tk_new = dict(tk_orig)
                            # Clear stale mandatory fee so L3 tax-inclusive grand total is NEVER double-counted!
                            tk_new.pop("mandatory_fee_orig", None)
                            tk_new.update({
                                "seller": f"{tk_orig.get('seller', 'OTA')} [L3预订页实核]",
                                "seller_type": tk_orig.get("seller_type") or "OTA",
                                "verification_tier": "BOOKING_CHECKED" if shot_l3 else "REFRESHED",
                                "currency": l3_ccy,
                                "price_orig": f"{float(l3_val):.2f}",
                                "hidden_city": bool(parsed_l3["hidden_city"]),
                                "baggage_summary": "；".join(bag_parts),
                                "booking_url": u_tk,
                                "evidence_path": shot_l3,
                            })
                            # P1-Baggage: Synchronize checked_bag_included, requested_baggage_included, and fee consistently!
                            if bag_exp is True:
                                tk_new["checked_bag_included"] = True
                                tk_new["checked_baggage_included"] = True
                                confirmed_pcs = max(1, int(parsed_l3.get("l3_checked_bag_pieces") or 1))
                                if req_bags_query <= confirmed_pcs:
                                    tk_new["requested_baggage_included"] = True
                                    tk_new.pop("requested_baggage_fee_orig", None)
                                else:
                                    tk_new["requested_baggage_included"] = False
                            elif bag_exp is False:
                                tk_new["checked_bag_included"] = False
                                tk_new["checked_baggage_included"] = False
                                if req_bags_query >= 1 or tk_new.get("requested_baggage_included") is True:
                                    tk_new["requested_baggage_included"] = False
                            updated_tks.append(tk_new)
                        else:
                            updated_tks.append(tk_orig)

                    if any_tk_verified:
                        if it_b.get("itinerary_id"):
                            l3_verified_base_ids.add(str(it_b["itinerary_id"]))
                        if recheck_seg_indices:
                            g_i = 0
                            for lg_c in legs_l3:
                                sgs_c = lg_c.get("segments") or []
                                for local_s_i, sg_c in enumerate(sgs_c):
                                    if (g_i + local_s_i) in recheck_seg_indices and local_s_i < len(sgs_c) - 1:
                                        sg_c["baggage_recheck_required"] = True
                                g_i += len(sgs_c)
                        # Copy full original itinerary metadata so `required_extras`, `visa_alt_tag`, `note`, etc. are preserved!
                        it_l3_out = json.loads(json.dumps(it_b, ensure_ascii=False))
                        it_l3_out.update({
                            "itinerary_id": f"l3-verified-{l3_i:02d}-{it_b.get('itinerary_id', 'it')}",
                            "purchase_structure": it_b.get("purchase_structure") or ("DIY" + str(len(updated_tks)) if len(updated_tks) > 1 else "SINGLE"),
                            "hidden_city": any_hc_it,
                            "legs": legs_l3,
                            "tickets": updated_tks,
                        })
                        extra_itineraries.append(it_l3_out)
                if confirmed_hc_flights:
                    # P1-HiddenCity: Clone & exclude already-L3-verified itineraries so base_itineraries isn't mutated or duplicated!
                    for sib in propagate_hidden_city_to_siblings(
                        base_itineraries or [],
                        confirmed_hc_flights,
                        final_dest_by_flight=hc_dest_map,
                        exclude_itinerary_ids=l3_verified_base_ids,
                        clone=True,
                    ):
                        extra_itineraries.append(sib)
    finally:
        _close_isolated_tab(cdp_base, target_id)

    # Deduplicate unexecuted_tasks cleanly
    dedup_unexec: list[dict[str, Any]] = []
    seen_unexec_k: set[tuple[str, str, str, str]] = set()
    for ut in unexecuted_tasks:
        uk = (
            str(ut.get("source") or ""),
            str(ut.get("route") or ""),
            str(ut.get("date") or ""),
            str(ut.get("url") or ""),
        )
        if uk in seen_unexec_k:
            continue
        seen_unexec_k.add(uk)
        dedup_unexec.append(ut)
    unexecuted_tasks = dedup_unexec

    failed_checks_count = sum(
        1 for c in checks
        if str(c.get("status") or "").upper() != "OK"
        or str(c.get("coverage_status") or "").upper() in ("PARSE_UNCONFIRMED", "CARD_PARSE_FAILED")
    )
    failed_l3_checks_count = sum(1 for c in l3_checks if str(c.get("status") or "").upper() != "OK")
    unexecuted_tasks_count = len(unexecuted_tasks)
    # P1-Coverage: Main-task & L3 terminal failures (CAPTCHA, login wall, TIMEOUT_RETRY_EXHAUSTED, CARD_PARSE_FAILED, etc.) MUST set coverage_incomplete=True!
    coverage_incomplete = bool(
        unexecuted_tasks_count > 0
        or unexecuted_starved_followups
        or unexecuted_explore_urls
        or unexecuted_l3_tasks
        or date_resolution_failed_count > 0
        or failed_checks_count > 0
        or failed_l3_checks_count > 0
        or plan_parse_warning
    )
    run_status = "PARTIAL" if coverage_incomplete else "COMPLETED"
    dual_rules = list(plan.get("dual_compare_rules") or [])
    cdp_audit_summary = {
        "status": run_status,
        "coverage_incomplete": coverage_incomplete,
        "tasks_available": effective_tasks_available,
        "tasks_planned": effective_tasks_planned,
        "failed_checks_count": failed_checks_count,
        "failed_l3_checks_count": failed_l3_checks_count,
        "unexecuted_tasks_count": unexecuted_tasks_count,
        "unexecuted_tasks": unexecuted_tasks,
        "unexecuted_starved_followups": unexecuted_starved_followups,
        "unexecuted_explore_urls": unexecuted_explore_urls,
        "unexecuted_l3_tasks": unexecuted_l3_tasks,
        "date_resolution_failed_count": date_resolution_failed_count,
        "blocked_sources": sorted(blocked_sources),
        "blocked_login_hosts": sorted(blocked_login_hosts),
        **({"dual_compare_rules": dual_rules} if dual_rules else {}),
        **({"plan_parse_warning": plan_parse_warning} if plan_parse_warning else {}),
    }
    return {
        "status": run_status, "run_utc": now_iso, "probe": probe,
        "tasks_available": effective_tasks_available, "tasks_planned": effective_tasks_planned,
        "failed_checks_count": failed_checks_count,
        "failed_l3_checks_count": failed_l3_checks_count,
        "unexecuted_tasks_count": unexecuted_tasks_count,
        "coverage_incomplete": coverage_incomplete,
        **({"dual_compare_rules": dual_rules} if dual_rules else {}),
        **({"plan_parse_warning": plan_parse_warning} if plan_parse_warning else {}),
        "checks_completed": len(checks),
        "cards_captured": len(captured_cards), "filtered_by_budget_count": filtered_by_budget_count,
        "unverified_browser_leads_count": len(unverified_browser_leads),
        "starved_followups_triggered": len(starved_followups),
        "unexecuted_starved_followups": unexecuted_starved_followups,
        "unexecuted_explore_urls": unexecuted_explore_urls,
        "unexecuted_l3_tasks": unexecuted_l3_tasks,
        "l3_checks_completed": len(l3_checks),
        "blocked_sources": sorted(blocked_sources),
        "blocked_login_hosts": sorted(blocked_login_hosts),
        "trip_queries_run": trip_queries_run, "trip_retries_run": trip_retries_run,
        "checks": checks, "l3_checks": l3_checks,
        "extra_payload": {
            "run_utc": now_iso,
            "itineraries": extra_itineraries,
            "unverified_browser_leads": unverified_browser_leads,
            "coverage": coverage_rows,
            "cdp_audit_summary": cdp_audit_summary,
        },
    }


def verify_from_plan(
    *,
    plan_path: str | None = None,
    output_path: str | None = None,
    evidence_dir: str | None = None,
    cdp_url: str = "http://127.0.0.1:9222",
    max_targets: int = 160,
    sources: list[str] | None = None,
    launch_chrome: bool = False,
    chrome_path: str | None = None,
    user_data_dir: str | None = None,
    headless: bool = False,
    interactive: bool = False,
    probe_only: bool = False,
    compress_evidence: bool = False,
    delay_min: float = 3.0,
    delay_max: float = 6.0,
    page_timeout: float = 25.0,
    discover_new_max_cny: float | None = None,
    verify_l3: bool = False,
    max_l3: int = 6,
) -> dict[str, Any]:
    """High-level CLI entry point for `flight_cli.py verify-cdp`."""
    _validate_loopback_url(cdp_url)
    port = urllib.parse.urlparse(cdp_url).port or 9222
    probe = probe_cdp(cdp_url)
    if not probe.get("ok") and launch_chrome:
        launch_res = launch_isolated_chrome(port=port, user_data_dir=Path(user_data_dir) if user_data_dir else None, chrome_path=chrome_path, headless=headless)
        if launch_res.get("ok"):
            probe = launch_res
        else:
            return {"status": "CDP_UNAVAILABLE", "probe": probe, "launch_error": launch_res.get("error")}
    if probe_only:
        return {"status": "PROBE_OK" if probe.get("ok") else "CDP_UNAVAILABLE", "probe": probe}
    if not plan_path:
        return {"status": "ERROR", "error": "--plan is required unless --probe-only is set.", "probe": probe}

    raw = json.loads(Path(plan_path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return {"status": "ERROR", "error": "Plan JSON must be an object.", "probe": probe}

    # P0-1: Propagate search-stage captcha_blocked_sources and coverage BLOCKED_BY_CAPTCHA blocks into CDP!
    init_blocked = _extract_initial_blocked_sources(raw)

    has_bvp = isinstance(raw.get("browser_verification_plan"), dict)
    has_bop = isinstance(raw.get("browser_only_plan"), dict)
    if has_bvp and has_bop:
        # P1-DualCompare: Merge BOTH Rule B (browser_verification_plan) AND Rule A (browser_only_plan) so Rule A is never dropped!
        bvp = dict(raw["browser_verification_plan"])
        bop = dict(raw["browser_only_plan"])
        plan_obj = bvp
        if isinstance(bop.get("stage1_explore_radar"), dict) and not isinstance(plan_obj.get("stage1_explore_radar"), dict):
            plan_obj["stage1_explore_radar"] = bop["stage1_explore_radar"]
        if isinstance(bop.get("stage2_deep_dive"), dict) and not isinstance(plan_obj.get("stage2_deep_dive"), dict):
            plan_obj["stage2_deep_dive"] = bop["stage2_deep_dive"]
        if isinstance(bop.get("multi_day_fallback_rule"), dict) and not isinstance(plan_obj.get("multi_day_fallback_rule"), dict):
            plan_obj["multi_day_fallback_rule"] = bop["multi_day_fallback_rule"]
        if isinstance(raw.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = raw["query"]
        elif isinstance(bop.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = bop["query"]
        plan_obj["search_mode"] = str(raw.get("search_mode") or "dual_compare")
        plan_obj["dual_compare_rules"] = ["RULE_B_HYBRID", "RULE_A_BROWSER_ONLY"]
    elif has_bvp:
        plan_obj = dict(raw["browser_verification_plan"])
        if isinstance(raw.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = raw["query"]
    elif has_bop:
        plan_obj = dict(raw["browser_only_plan"])
        if isinstance(raw.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = raw["query"]
        plan_obj.setdefault("search_mode", "browser_only")
    else:
        plan_obj = dict(raw)

    if init_blocked:
        merged_cbs = sorted(init_blocked | {_normalize_blocked_source_name(str(x)) for x in (plan_obj.get("captcha_blocked_sources") or []) if str(x).strip()})
        plan_obj["captcha_blocked_sources"] = merged_cbs
    if isinstance(raw.get("fx_snapshot"), dict) and not isinstance(plan_obj.get("fx_snapshot"), dict):
        plan_obj["fx_snapshot"] = raw["fx_snapshot"]
    if raw.get("search_mode") and not plan_obj.get("search_mode"):
        plan_obj["search_mode"] = raw["search_mode"]
    base_its = raw.get("itineraries") if isinstance(raw.get("itineraries"), list) else None
    ev_dir_path = Path(evidence_dir).resolve() if evidence_dir else None

    res = run_cdp_verification(
        plan_obj, cdp_url=str(probe.get("cdp_url") or cdp_url), scope="all", max_items=max(1, int(max_targets)),
        sources=sources, evidence_dir=ev_dir_path, delay_min=delay_min, delay_max=delay_max,
        page_timeout=page_timeout, interactive=interactive, base_itineraries=base_its,
        discover_new_max_cny=discover_new_max_cny, verify_l3=verify_l3, max_l3=max_l3,
        initial_blocked_sources=init_blocked,
    )
    if compress_evidence and ev_dir_path is not None and ev_dir_path.exists():
        try:
            from evidence_compressor import compress_evidence_dir, resolve_compressed_evidence_path

            res["compression"] = compress_evidence_dir(ev_dir_path, in_place=True)
            for chk in res.get("checks") or []:
                if chk.get("evidence_path"):
                    chk["evidence_path"] = resolve_compressed_evidence_path(chk["evidence_path"])
            for l3c in res.get("l3_checks") or []:
                if l3c.get("evidence_path"):
                    l3c["evidence_path"] = resolve_compressed_evidence_path(l3c["evidence_path"])
            ex_pl = res.get("extra_payload") or {}
            for it_ex in ex_pl.get("itineraries") or []:
                for tk_ex in it_ex.get("tickets") or []:
                    if tk_ex.get("evidence_path"):
                        tk_ex["evidence_path"] = resolve_compressed_evidence_path(tk_ex["evidence_path"])
            for cov_ex in ex_pl.get("coverage") or []:
                ev_v = str(cov_ex.get("evidence") or "")
                if ev_v and not ev_v.startswith(("http://", "https://")):
                    cov_ex["evidence"] = resolve_compressed_evidence_path(ev_v)
        except Exception as exc:
            res["compression_error"] = str(exc)

    if output_path and isinstance(res.get("extra_payload"), dict):
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res["extra_payload"], ensure_ascii=False, indent=2), encoding="utf-8")
        res["output_path"] = str(out_p)
    return res
