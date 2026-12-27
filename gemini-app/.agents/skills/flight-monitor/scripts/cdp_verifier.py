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

_CAPTCHA_PATTERNS = (
    "verify you are human",
    "verify that you are human",
    "please verify that you",
    "are you a robot",
    "complete the captcha",
    "unusual traffic from your computer",
    "our systems have detected unusual traffic",
    "whaleguard",
    "slide to verify",
    "please complete the security check",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "cf-turnstile",
    "perimeterx",
    "datadome",
    "captcha-delivery",
    "cloudflare",
    "reference #18.",
    "请完成安全验证",
    "人机验证",
    "滑块验证",
    "安全验证",
)

_LOGIN_WALL_PATTERNS = (
    "sign in to continue",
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


def detect_page_status(
    title: str,
    body_text: str,
    url: str = "",
    *,
    error_text: str = "",
    has_captcha_dom: bool = False,
) -> tuple[str, str]:
    """Classify a rendered page into OK / OOPS_ERROR / BLOCKED_BY_CAPTCHA / LOGIN_WALL / BLOCKED_BY_ACCESS_DENIED / NAV_ERROR / EMPTY_PAGE."""
    hay = f"{title}\n{body_text}".lower()
    url_l = str(url or "").lower()
    if has_captcha_dom or any(tok in url_l for tok in ("/sorry/", "captcha-delivery", "datadome", "cf-chl", "challenge-platform")):
        return "BLOCKED_BY_CAPTCHA", "Anti-bot CAPTCHA/WAF DOM or challenge URL detected (strict halt; zero bypass)."
    if any(p in hay for p in _CAPTCHA_PATTERNS) or ("access denied" in hay and ("reference #" in hay or "akamai" in hay or "edgesuite" in hay)):
        return "BLOCKED_BY_CAPTCHA", "Anti-bot CAPTCHA/WAF challenge detected (strict halt; zero bypass)."
    if any(p in hay for p in _LOGIN_WALL_PATTERNS) and len(body_text.strip()) < 3000:
        return "LOGIN_WALL", "Login wall detected (strict halt; zero credential entry)."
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


def parse_google_flights_cards(
    raw_cards: list[str],
    dep_date: str,
    page_currency: str = "",
    *,
    allowed_arr_iatas: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse structured flight cards from Google Flights DOM (`li` elements) without page-lowest misbinding."""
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

        price_val: float | None = None
        ccy = (page_currency or "").strip().upper()
        sym_ccy = {
            "CN¥": "CNY", "CNY": "CNY", "JP¥": "JPY", "JPY": "JPY", "€": "EUR", "EUR": "EUR",
            "US$": "USD", "$": "USD", "USD": "USD", "£": "GBP", "GBP": "GBP",
            "HK$": "HKD", "HKD": "HKD", "S$": "SGD", "SGD": "SGD", "AU$": "AUD", "AUD": "AUD", "CA$": "CAD", "CAD": "CAD",
        }
        for ln in reversed(lines):
            m_p = re.search(
                r"(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|CNY|JPY|EUR|USD|GBP|HKD|SGD|AUD|CAD)\s*([0-9][0-9,]{0,7}(?:\.[0-9]{1,2})?)",
                ln,
            )
            if m_p:
                sym = m_p.group(1).upper()
                val = float(m_p.group(2).replace(",", ""))
                ccy = sym_ccy.get(sym) or (page_currency or "").strip().upper() or ("JPY" if val >= 15000.0 else "CNY")
                if 0.0 < val <= _MAX_FARE_BY_CCY.get(ccy, 200000.0):
                    price_val = val
                    break
        if price_val is None or not ccy:
            continue

        stops = 0
        via_codes: list[str] = []
        is_self = any(
            re.search(r"self[\s-]*transfer|separate\s+tickets?|自转|单独出票|分开出票|非联程", ln, re.IGNORECASE)
            for ln in lines
        )
        for idx_l, ln in enumerate(lines):
            if re.match(r"^(?:nonstop|直飞)$", ln, re.IGNORECASE):
                stops = 0
                break
            m_st = re.match(r"^(\d+)\s*stops?$|^(\d+)\s*次(?:中转|经停)$", ln, re.IGNORECASE)
            if m_st:
                stops = int(m_st.group(1) or m_st.group(2) or 1)
                if idx_l + 1 < len(lines):
                    cand_v = re.findall(r"\b([A-Z]{3})\b", lines[idx_l + 1])
                    via_codes = [c for c in cand_v if c not in {dep_iata, arr_iata, "CO2", "MIN", "HRS", "UTC"}]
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
            if not re.search(r"\d{1,2}:\d{2}|[A-Z]{3}\s*[–\-—]\s*[A-Z]{3}|\b(?:hr|min|nonstop|stop|kg|co2e?|emissions?|avoid|separate tickets)\b|self transfer|直飞|经停|排放", ln_s, re.IGNORECASE):
                airline_txt = ln_s
                break

        out.append({
            "source": "Google Flights", "dep_iata": dep_iata, "arr_iata": arr_iata,
            "dep_date": dep_date[:10], "dep_hm": dep_hm, "arr_hm": arr_hm,
            "arr_date": _add_days_iso(dep_date[:10], arr_off), "arr_offset": arr_off,
            "stops": stops, "via_iatas": via_codes, "duration_min": dur_min,
            "airline": airline_txt or "Airline", "carrier_code": guess_carrier_code(airline_txt),
            "self_transfer": is_self, "checked_bag": False,
            "bag_note": "Verify baggage on airline/OTA (Google Flights Cheapest L1/L2)",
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

        prices: list[tuple[str, float]] = []
        for ln in lines[i2:]:
            m_p = re.search(r"\b(CNY|USD|EUR|JPY|GBP|HKD|SGD|AUD|CAD)\s*([0-9][0-9,]{0,7}(?:\.[0-9]{1,2})?)", ln)
            if m_p:
                val_p = float(m_p.group(2).replace(",", ""))
                if val_p > 0.0:
                    prices.append((m_p.group(1).upper(), val_p))
            else:
                m_y = re.search(r"(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$)\s*([0-9][0-9,]{0,7}(?:\.[0-9]{1,2})?)", ln)
                if m_y:
                    sym, val = m_y.group(1), float(m_y.group(2).replace(",", ""))
                    if val > 0.0:
                        c_map = {
                            "JP¥": "JPY", "CN¥": "CNY", "HK$": "HKD", "US$": "USD",
                            "CA$": "CAD", "AU$": "AUD", "S$": "SGD", "$": "USD", "€": "EUR", "£": "GBP",
                        }
                        prices.append((c_map.get(sym, default_ccy), val))
        if not prices:
            continue
        ccy, price_val = prices[0]
        if price_val <= 0.0 or price_val > _MAX_FARE_BY_CCY.get(ccy, 200000.0):
            continue

        from ranking_engine import ticket_has_checked_baggage

        bag_lines = [
            ln for ln in lines
            if re.search(r"bag(?:gage)?|checked|hold|carry[\s-]*on|cabin\s*bag|托运|行李|手提", ln, re.IGNORECASE)
        ]
        bag_blob = " | ".join(bag_lines)
        if bag_blob:
            has_checked_bag: bool | None = bool(ticket_has_checked_baggage({"baggage_summary": bag_blob}))
            bag_note = bag_blob[:180]
        else:
            has_checked_bag = None
            bag_note = "Verify checked baggage on Trip.com (no baggage badge on card)"
        airline_lines = [ln for ln in lines[:i1] if not re.search(r"cheapest|lowest|included|co2e|operated by|self-transfer|carry-on|低价|含托运", ln, re.IGNORECASE)]
        airline_txt = airline_lines[0] if airline_lines else "Airline"

        mid_blob = " ".join(lines[i1 + 1 : i2])
        if re.search(r"\bnonstop\b|\bdirect\b|直飞", mid_blob, re.IGNORECASE):
            stops = 0
        else:
            m_st = re.search(r"(\d+)\s*stops?|(\d+)\s*次(?:中转|经停)", mid_blob, re.IGNORECASE)
            stops = int(m_st.group(1) or m_st.group(2)) if m_st else 1
        via_codes = [c for c in re.findall(r"\b([A-Z]{3})\b", mid_blob) if c not in {dep_iata, arr_iata, "NON", "DIR", "VIA"} and not re.match(r"^T\d", c)]
        is_self = bool(re.search(r"self[- ]transfer|separate|自转|非联程", txt, re.IGNORECASE))
        m_d = re.search(r"(?:(\d+)\s*(?:h|hr|小时))?\s*(?:(\d+)\s*(?:m|min|分))?", mid_blob, re.IGNORECASE)
        dur_min = (int(m_d.group(1) or 0) * 60 + int(m_d.group(2) or 0)) if (m_d and (m_d.group(1) or m_d.group(2))) else 0

        out.append({
            "source": "Trip.com", "dep_iata": dep_iata, "arr_iata": arr_iata,
            "dep_date": dep_date[:10], "dep_hm": dep_hm, "arr_hm": arr_hm,
            "arr_date": _add_days_iso(dep_date[:10], arr_off), "arr_offset": arr_off,
            "stops": stops, "via_iatas": via_codes, "duration_min": dur_min,
            "airline": airline_txt, "carrier_code": guess_carrier_code(airline_txt),
            "self_transfer": is_self, "checked_bag": has_checked_bag, "bag_note": bag_note,
            "currency": ccy, "price_orig": price_val,
        })
    return out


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
                    const cheapestActive = Boolean(cheapEl && (/active|selected|on|cur/i.test(cheapEl.className || '') || cheapEl.getAttribute('aria-selected') === 'true' || cheapEl.getAttribute('aria-pressed') === 'true'));
                    const hasCaptchaDom = Boolean(document.querySelector('iframe[src*="turnstile"], iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="datadome"], iframe[src*="captcha-delivery"], .cf-turnstile, .g-recaptcha, [id*="captcha" i], [class*="captcha" i]'));
                    const bodyText = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 4000) : '';
                    window.scrollTo(0, 0);
                    return JSON.stringify({heads, sortTabs, cheapestActive, hasCaptchaDom, remaining, bodyText});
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
                "reset_confirmed": (len(rem) == 0) and has_cheap_tab and (cheap_act is not False),
                "remaining_active_filters": rem,
                "body_text": str(obj.get("bodyText") or ""),
            }
    except Exception as exc:
        return {"heads": [], "sort_tabs": [], "reset_confirmed": False, "remaining_active_filters": [], "body_text": "", "error": str(exc)}
    return {"heads": [], "sort_tabs": [], "reset_confirmed": False, "remaining_active_filters": [], "body_text": ""}


def index_base_itineraries(base_itineraries: list[dict[str, Any]] | None, airports: dict[str, Any] | None = None) -> dict[str, Any]:
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    by_exact: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = {}
    by_utc_5m: dict[tuple[str, str, int, int], list[tuple[float, float, dict[str, Any]]]] = {}
    by_url: dict[str, dict[str, Any]] = {}
    for it in base_itineraries or []:
        if not isinstance(it, dict):
            continue
        segs = [s for leg in (it.get("legs") or []) for s in (leg.get("segments") or [])]
        if not segs:
            continue
        d_iata = str(segs[0].get("dep_iata") or "").strip().upper()
        a_iata = str(segs[-1].get("arr_iata") or "").strip().upper()
        d_loc = str(segs[0].get("dep_local") or "").strip()
        a_loc = str(segs[-1].get("arr_local") or "").strip()
        if d_iata and a_iata and len(d_loc) >= 16 and len(a_loc) >= 16:
            by_exact.setdefault((d_iata, a_iata, d_loc[:10], d_loc[11:16], a_loc[:10], a_loc[11:16]), []).append(it)
            try:
                d_tz = segs[0].get("dep_tz") or (ap_db.get(d_iata) or {}).get("tz")
                a_tz = segs[-1].get("arr_tz") or (ap_db.get(a_iata) or {}).get("tz")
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
    """Match a parsed browser card to a UNIQUE compatible base itinerary (dep/arr dates, <=300s UTC, stops, carrier, via_iatas)."""

    def _card_compatible(it_c: dict[str, Any]) -> bool:
        lgs_c = it_c.get("legs") or []
        leg0_segs = (lgs_c[0].get("segments") or []) if lgs_c and isinstance(lgs_c[0], dict) else []
        if not leg0_segs:
            return False
        c_ret = str(card.get("ret_date") or "").strip()
        if c_ret and len(lgs_c) < 2:
            return False
        if not c_ret and len(lgs_c) >= 2:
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
    hidden_city = bool(re.search(r"hidden[\s\-]*city|throwaway\s*ticket|finishes\s+in\s+[^,.\n]+.*?(?:layover|get\s+off)|甩尾|弃程", txt, re.IGNORECASE | re.DOTALL))
    m_hd = re.search(r"finishes\s+in\s+([^,.\n]+)", txt, re.IGNORECASE)
    hidden_dest = m_hd.group(1).strip()[:40] if m_hd else ""
    no_bag_strict = bool(re.search(r"can[’']t\s+bring\s+checked\s+or\s+cabin\s+baggage|no\s+checked\s+or\s+cabin\s+bag", txt, re.IGNORECASE))
    self_tx = bool(re.search(r"self[- ]transfer|collect\s+and\s+re-check|重新值机|重新托运", txt, re.IGNORECASE))

    sym_to_ccy = {
        "JP¥": "JPY", "JPY": "JPY", "CN¥": "CNY", "CNY": "CNY", "RMB": "CNY",
        "HK$": "HKD", "HKD": "HKD", "US$": "USD", "USD": "USD", "$": "USD",
        "CA$": "CAD", "CAD": "CAD", "AU$": "AUD", "AUD": "AUD", "S$": "SGD", "SGD": "SGD",
        "€": "EUR", "EUR": "EUR", "£": "GBP", "GBP": "GBP",
    }
    inferred_yen_ccy = detect_page_currency(txt, explicit_hint=page_currency) or "CNY"
    price_re = re.compile(
        r"(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|\b(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|SGD|AUD|CAD)\b)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        re.IGNORECASE,
    )
    grand_total_re = re.compile(
        r"\b(?:locked\s+price|total\s+(?:price|due|amount|fare|to\s+pay)|grand\s+total|final\s+(?:price|total)|amount\s+due|pay\s+now|incl\.?\s*tax|including\s+tax|taxes\s+included|flight\s+total)\b|"
        r"应付总价|含税总价|机票总价|订单总价|实付金额|总价|总计|合计",
        re.IGNORECASE,
    )
    adult_base_re = re.compile(
        r"\b(?:standard\s+adult|adult\s+economy|adult\s+fare|base\s+fare)\b|成人标准|标准经济舱|成人票价",
        re.IGNORECASE,
    )
    non_flight_promo_re = re.compile(
        r"\b(?:hotel\s+deals?|car\s+rental|airport\s+transfer|lounge\s+pass|travel\s+insurance|recommended\s+stays?)\b|酒店特惠|租车优惠|贵宾厅",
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
    pending_restricted = False
    clean_lines: list[str] = []
    grand_total_prices: list[tuple[str, float]] = []
    adult_base_prices: list[tuple[str, float]] = []
    for raw_ln in re.split(r"[\r\n|;；]+", txt):
        ln = raw_ln.strip()
        if not ln:
            pending_restricted = False
            continue
        ln_prices = _extract_prices_with_ccy(ln)
        if _RESTRICTED_FARE_RE.search(ln) or _STUDENT_RESTRICTED_RE.search(ln):
            if ln_prices:
                restricted_excluded = True
                pending_restricted = False
            else:
                # Multiline restricted heading (e.g. "Senior fare\nCN¥1,999") taints the immediate next price-only line
                pending_restricted = True
            continue
        if pending_restricted:
            if ln_prices and not grand_total_re.search(ln) and not adult_base_re.search(ln):
                restricted_excluded = True
                pending_restricted = False
                continue
            pending_restricted = False
        if non_flight_promo_re.search(ln) and not grand_total_re.search(ln) and not adult_base_re.search(ln):
            continue
        clean_lines.append(ln)
        if ln_prices:
            if grand_total_re.search(ln):
                grand_total_prices.extend(ln_prices)
            elif adult_base_re.search(ln):
                adult_base_prices.extend(ln_prices)
    clean_txt = "\n".join(clean_lines)

    l3_ccy: str | None = None
    l3_val: float | None = None
    m_lock = re.search(
        r"locked\s+price\s+of\s*(JP¥|CN¥|HK\$|US\$|CA\$|AU\$|S\$|€|£|¥|￥|\$|\b(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|SGD|AUD|CAD)\b)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        clean_txt,
        re.IGNORECASE,
    )
    if m_lock:
        raw_s = m_lock.group(1)
        l3_ccy = (inferred_yen_ccy if inferred_yen_ccy in ("JPY", "CNY") else "CNY") if raw_s in ("¥", "￥") else (sym_to_ccy.get(raw_s) or sym_to_ccy.get(raw_s.upper()) or "CNY")
        l3_val = float(m_lock.group(2).replace(",", ""))
    elif grand_total_prices:
        # Tax-inclusive grand total strictly takes priority over base adult fare (never pick cheaper base fare over tax-inclusive total!)
        cny_gt = [p for p in grand_total_prices if p[0] == "CNY"]
        pool_gt = cny_gt if cny_gt else grand_total_prices
        l3_ccy, l3_val = max(pool_gt, key=lambda kv: kv[1])
    elif adult_base_prices:
        cny_ab = [p for p in adult_base_prices if p[0] == "CNY"]
        pool_ab = cny_ab if cny_ab else adult_base_prices
        if base_price_cny > 0 and all(p[0] == "CNY" for p in pool_ab):
            near = [p for p in pool_ab if abs(p[1] - base_price_cny) / base_price_cny <= 0.45]
            l3_ccy, l3_val = min(near, key=lambda kv: abs(kv[1] - base_price_cny)) if near else min(pool_ab, key=lambda kv: kv[1])
        else:
            l3_ccy, l3_val = min(pool_ab, key=lambda kv: kv[1])

    bag_explicit: bool | None = None
    if hidden_city or no_bag_strict:
        bag_explicit = False
    elif re.search(r"checked\s+bag(?:gage)?|hold\s+bag|免费托运|托运行李", clean_txt, re.IGNORECASE):
        from ranking_engine import ticket_has_checked_baggage

        bag_lns = [l for l in clean_lines if re.search(r"checked|hold|bag(?:gage)?|托运|行李", l, re.IGNORECASE)]
        if bag_lns:
            bag_explicit = bool(ticket_has_checked_baggage({"baggage_summary": " | ".join(bag_lns)}))

    return {
        "hidden_city": hidden_city, "hidden_city_final_dest": hidden_dest,
        "no_cabin_or_checked_bag": no_bag_strict, "self_transfer_recheck": self_tx,
        "restricted_fare_excluded": restricted_excluded,
        "l3_currency": l3_ccy,
        "l3_price_orig": l3_val,
        "l3_price_cny": l3_val if (l3_val is not None and l3_ccy == "CNY") else None,
        "l3_checked_bag_explicit": bag_explicit,
    }


def propagate_hidden_city_to_siblings(
    itineraries: list[dict[str, Any]],
    confirmed_hc_flights: set[tuple[str, str]],
    *,
    final_dest_by_flight: dict[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    if not confirmed_hc_flights:
        return []
    dest_map = final_dest_by_flight or {}
    updated_siblings: list[dict[str, Any]] = []
    for it in itineraries or []:
        tks = it.get("tickets") or []
        if not tks or "kiwi" not in str(tks[0].get("seller") or "").lower():
            continue
        segs = [s for leg in (it.get("legs") or []) for s in (leg.get("segments") or [])]
        hit_key = next(
            (
                (re.sub(r"[^A-Z0-9]", "", str(s.get("operating_flight_no") or s.get("flight_no") or "").upper()), str(s.get("dep_local") or "")[:10])
                for s in segs
                if (re.sub(r"[^A-Z0-9]", "", str(s.get("operating_flight_no") or s.get("flight_no") or "").upper()), str(s.get("dep_local") or "")[:10]) in confirmed_hc_flights
            ),
            None,
        )
        if hit_key is None:
            continue
        it["hidden_city"] = True
        dest_n = f"->{dest_map[hit_key]}" if dest_map.get(hit_key) else ""
        hc_prefix = f"⚠甩尾弃程票(Hidden-City{dest_n}·严禁托运行李/仅限随身个人小包)"
        for tk in tks:
            tk["hidden_city"] = True
            tk["checked_bag_included"] = False
            tk["checked_baggage_included"] = False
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
) -> tuple[str, str, list[str]]:
    """Infer (hub, direction_side, anchor_iatas) supporting forward, reverse, open-jaw return legs, and Trip.com URL fallback."""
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

    is_rev = bool(pq.get("is_reverse_region"))
    if not is_rev and base_origs and base_dests and len(base_origs) > len(base_dests) and len(base_dests) <= 3:
        is_rev = True

    lh_u = str(leg_hint or "").strip().upper()
    is_return_leg = lh_u in ("RETURN", "INBOUND", "INBOUND_ONE_WAY", "RET", "BACK")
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
    target_gf: list[dict[str, Any]] = []
    target_tr: list[dict[str, Any]] = []
    batch_gf: list[dict[str, Any]] = []
    wave_tr: list[dict[str, Any]] = []

    def _split_date_spec(raw_dt: str, url_s: str = "") -> tuple[str, str]:
        s = str(raw_dt or "").strip()
        if ".." in s:
            p0, p1 = [x.strip() for x in s.split("..", 1)]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p0) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p1):
                return p0, p1
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return s, ""
        m_dd = re.search(r"[?&](?:ddate|date)=(\d{4}-\d{2}-\d{2})\b", url_s or "")
        m_rd = re.search(r"[?&]rdate=(\d{4}-\d{2}-\d{2})\b", url_s or "")
        if m_dd:
            return m_dd.group(1), (m_rd.group(1) if m_rd else "")
        return "", ""

    def _push(bucket: list[dict[str, Any]], item: dict[str, Any]) -> None:
        if norm_srcs and _norm_src_token(str(item.get("source") or "")) not in norm_srcs:
            return
        u = str(item.get("url") or "").strip()
        if u and u not in seen_urls:
            seen_urls.add(u)
            if item.get("url_fallback") and str(item["url_fallback"]).strip() == u:
                item["url_fallback"] = None
            dd = str(item.get("dep_date") or "").strip()
            rd = str(item.get("ret_date") or "").strip()
            if not dd:
                dd, rd2 = _split_date_spec(str(item.get("date") or ""), u)
                if not rd:
                    rd = rd2
            item["dep_date"] = dd
            item["ret_date"] = rd
            item["trip_type"] = "ROUND_TRIP" if rd else "ONE_WAY"
            if dd and not str(item.get("date") or "").strip():
                item["date"] = f"{dd}..{rd}" if rd else dd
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
                dt = str(leg_u.get("date") or leg_u.get("dep_date") or tgt.get("dep_date") or "")
                ret_dt = str(leg_u.get("return_date") or leg_u.get("ret_date") or tgt.get("return_date") or "")
                dt_disp = f"{dt}..{ret_dt}" if (dt and ret_dt and ".." not in dt) else dt
                h_inf, d_side, anc_i = _infer_route_hub_and_dir(route, plan_q, leg_hint=leg_hint, url=tr_u or gf_u)
                if gf_u:
                    _push(target_gf, {
                        "kind": "GOOGLE_FLIGHTS_TARGET", "source": "Google Flights", "itinerary_id": it_id,
                        "flights": flights, "route": route, "date": dt_disp, "dep_date": dt[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt[:10]) else "",
                        "ret_date": ret_dt[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ret_dt[:10]) else "",
                        "url": gf_u, "url_fallback": gf_fb or None,
                    })
                if tr_u:
                    _push(target_tr, {
                        "kind": "TRIP_COM_TARGET", "source": "Trip.com", "itinerary_id": it_id, "flights": flights,
                        "hub": h_inf, "direction_side": d_side, "anchor_iatas": anc_i, "leg": leg_hint,
                        "route": route, "date": dt_disp, "dep_date": dt[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt[:10]) else "",
                        "ret_date": ret_dt[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ret_dt[:10]) else "",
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
                    if not str(du or "").strip():
                        continue
                    dd, rd = _split_date_spec(str(dk), str(du))
                    eff_rd = rd or b_single_ret_hint
                    disp_dk = f"{dd}..{eff_rd}" if (dd and eff_rd and ".." not in str(dk)) else str(dk).strip()
                    expanded_entries.append((disp_dk, dd, eff_rd, str(du).strip(), str(by_d_fb.get(dk) or "").strip()))
            elif isinstance(by_d, list) and by_d:
                for ent in by_d:
                    if not isinstance(ent, dict) or not str(ent.get("url") or "").strip():
                        continue
                    dk_s = str(ent.get("date") or ent.get("depart_date") or "").strip()
                    rd_s = str(ent.get("return_date") or ent.get("ret_date") or "").strip()
                    dd, rd2 = _split_date_spec(dk_s, str(ent["url"]))
                    eff_rd = rd_s[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rd_s[:10]) else rd2
                    disp_s = f"{dd}..{eff_rd}" if (dd and eff_rd) else (dk_s or dd)
                    expanded_entries.append((disp_s, dd, eff_rd, str(ent["url"]).strip(), str(ent.get("url_fallback") or "").strip()))

            # R2-P0-11: Long multi-day OW / RT windows MUST expand into concrete per-date / per-pair URLs (NEVER comma-join dates!)
            if not expanded_entries:
                dates_l = [str(d).strip()[:10] for d in (b.get("dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d).strip()[:10])]
                if not dates_l:
                    bd = str(b.get("best_date") or plan_q.get("departure_date") or "").strip()[:10]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bd):
                        dates_l = [bd]
                ret_dates_l = [str(r).strip()[:10] for r in (b.get("return_dates") or []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r).strip()[:10])]
                if not ret_dates_l:
                    br = str(b.get("best_return_date") or plan_q.get("return_date") or "").strip()[:10]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", br):
                        ret_dates_l = [br]
                base_u = str(b.get("google_flights_url") or "").strip()
                best_d_b = str(b.get("best_date") or (dates_l[0] if dates_l else "")).strip()[:10]
                best_r_b = str(b.get("best_return_date") or (ret_dates_l[0] if ret_dates_l else "")).strip()[:10]

                if (len(dates_l) > 1 or len(ret_dates_l) > 1) and gf_o_toks and gf_d_toks:
                    import search_engine as se

                    orig_arg = gf_o_toks if len(gf_o_toks) > 1 else gf_o_toks[0]
                    dest_arg = gf_d_toks if len(gf_d_toks) > 1 else gf_d_toks[0]
                    pairs_to_gen: list[tuple[str, str]] = []
                    if ret_dates_l:
                        for d_i in dates_l:
                            for r_i in ret_dates_l:
                                if r_i >= d_i:
                                    pairs_to_gen.append((d_i, r_i))
                    else:
                        pairs_to_gen = [(d_i, "") for d_i in dates_l]
                    for d_i, r_i in pairs_to_gen:
                        if base_u and d_i == best_d_b and r_i == best_r_b:
                            u_gen = base_u
                            fb_gen = fb_default
                        else:
                            legs_g = [{"origin": orig_arg, "destination": dest_arg, "date": d_i}]
                            if r_i:
                                legs_g.append({"origin": dest_arg, "destination": orig_arg, "date": r_i})
                            u_gen = se.build_google_flights_url(
                                legs_g, cabin=cabin_b, adults=adults_b, currency=None, tfu=se.GOOGLE_FLIGHTS_CHEAPEST_EXPANDED_TFU,
                            )
                            fb_gen = ""
                        disp_g = f"{d_i}..{r_i}" if r_i else d_i
                        expanded_entries.append((disp_g, d_i, r_i, u_gen, fb_gen))
                elif base_u:
                    d0 = dates_l[0] if dates_l else ""
                    r0 = ret_dates_l[0] if ret_dates_l else ""
                    disp0 = f"{d0}..{r0}" if (d0 and r0) else d0
                    expanded_entries.append((disp0, d0, r0, base_u, fb_default))

            for dt_s, dep_d_s, ret_d_s, u_s, fb_s in expanded_entries:
                eff_fb = fb_s or (fb_default if not by_d else "")
                _push(batch_gf, {
                    "kind": "GOOGLE_FLIGHTS_BATCH", "source": "Google Flights",
                    "itinerary_id": f"gf-batch-{bno}-{dt_s or 'all'}", "batch_no": bno,
                    "direction_side": dir_side, "origins": origins, "destinations": destinations,
                    "gf_origin_tokens": gf_o_toks, "gf_dest_tokens": gf_d_toks,
                    "destination_query": dest_q, "cabin": cabin_b, "adults": adults_b,
                    "flights": [], "route": f"{','.join(origins)}->{dest_q}",
                    "date": dt_s, "dep_date": dep_d_s, "ret_date": ret_d_s,
                    "url": u_s, "url_fallback": eff_fb or None,
                })

        # Support Rule A browser_only_plan `stage2_deep_dive.google_flights_browser_urls` (and expand dates when present)
        st2 = plan.get("stage2_deep_dive") if isinstance(plan.get("stage2_deep_dive"), dict) else {}
        for g_idx, g_ent in enumerate(st2.get("google_flights_browser_urls") or [], 1):
            if not isinstance(g_ent, dict) or not str(g_ent.get("url") or "").strip():
                continue
            by_d_g = g_ent.get("google_flights_urls_by_date")
            if isinstance(by_d_g, dict) and by_d_g:
                for dk_g, du_g in by_d_g.items():
                    if str(du_g or "").strip():
                        dd_g, rd_g = _split_date_spec(str(dk_g), str(du_g))
                        _push(batch_gf, {
                            "kind": "GOOGLE_FLIGHTS_DEEP_DIVE", "source": "Google Flights",
                            "itinerary_id": f"gf-deep-{g_idx}-{dk_g}", "flights": [],
                            "route": str(g_ent.get("route") or ""), "date": str(dk_g),
                            "dep_date": dd_g, "ret_date": rd_g,
                            "url": str(du_g).strip(), "url_fallback": None,
                        })
            else:
                dt_g = str(g_ent.get("date") or g_ent.get("best_date") or "")
                rt_g = str(g_ent.get("return_date") or g_ent.get("best_return_date") or "")
                disp_g = f"{dt_g}..{rt_g}" if (dt_g and rt_g and ".." not in dt_g) else dt_g
                dd_g, rd_g = _split_date_spec(disp_g, str(g_ent["url"]))
                _push(batch_gf, {
                    "kind": "GOOGLE_FLIGHTS_DEEP_DIVE", "source": "Google Flights",
                    "itinerary_id": f"gf-deep-{g_idx}", "flights": [],
                    "route": str(g_ent.get("route") or ""), "date": disp_g,
                    "dep_date": dd_g, "ret_date": rd_g,
                    "url": str(g_ent["url"]).strip(), "url_fallback": str(g_ent.get("url_fallback") or "").strip() or None,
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
            h_inf, d_side_inf, anc_inf = _infer_route_hub_and_dir(route_t, plan_q, leg_hint=leg_t, url=u_hint_t)
            if not hub:
                hub = h_inf
            dir_side_t = str(tr.get("direction_side") or d_side_inf)
            anchor_t = list(tr.get("anchor_iatas") or anc_inf)
            by_d_tr = tr.get("trip_com_urls_by_date")
            tr_entries: list[tuple[str, str]] = []
            if isinstance(by_d_tr, dict) and by_d_tr:
                tr_entries = [(str(dk).strip(), str(du).strip()) for dk, du in by_d_tr.items() if str(du or "").strip()]
            if not tr_entries:
                u = str(tr.get("trip_com_url") or "").strip()
                if u:
                    b_dt = str(tr.get("best_date") or "")
                    b_rt = str(tr.get("best_return_date") or "")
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
        # Support Rule A browser_only_plan `stage2_deep_dive.trip_com_browser_urls`
        st2 = plan.get("stage2_deep_dive") if isinstance(plan.get("stage2_deep_dive"), dict) else {}
        for t_idx, t_ent in enumerate(st2.get("trip_com_browser_urls") or [], 1):
            if not isinstance(t_ent, dict):
                continue
            route_t2 = str(t_ent.get("route") or "")
            leg_t2 = str(t_ent.get("leg") or t_ent.get("direction") or "")
            u_base2 = str(t_ent.get("url") or "").strip()
            h_inf2, d_side2, anc_inf2 = _infer_route_hub_and_dir(route_t2, plan_q, leg_hint=leg_t2, url=u_base2)
            by_d2 = t_ent.get("trip_com_urls_by_date")
            entries2: list[tuple[str, str]] = []
            if isinstance(by_d2, dict) and by_d2:
                entries2 = [(str(dk).strip(), str(du).strip()) for dk, du in by_d2.items() if str(du or "").strip()]
            elif u_base2:
                entries2 = [(str(t_ent.get("date") or ""), u_base2)]
            for dt_t2, u_t2 in entries2:
                dd_t2, rd_t2 = _split_date_spec(dt_t2, u_t2)
                _push(wave_tr, {
                    "kind": "TRIP_COM_WAVE", "source": "Trip.com",
                    "itinerary_id": f"trip-deep-{t_ent.get('hub') or h_inf2 or t_idx}-{dt_t2 or 'best'}",
                    "hub": str(t_ent.get("hub") or h_inf2).strip().upper(),
                    "direction_side": str(t_ent.get("direction_side") or d_side2),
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
                "  const hasCaptchaDom = Boolean(document.querySelector('iframe[src*=\"turnstile\"], iframe[src*=\"recaptcha\"], iframe[src*=\"hcaptcha\"], iframe[src*=\"datadome\"], iframe[src*=\"captcha-delivery\"], .cf-turnstile, .g-recaptcha, .h-captcha, #cf-challenge-running, [id*=\"captcha\" i], [class*=\"captcha\" i]'));"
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
    """Return (dep_date, ret_date) prioritizing explicit dep_date/ret_date fields, date pairs, and URL params."""
    exp_d = str(task.get("dep_date") or "").strip()[:10]
    exp_r = str(task.get("ret_date") or "").strip()[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", exp_d):
        return exp_d, (exp_r if re.fullmatch(r"\d{4}-\d{2}-\d{2}", exp_r) else "")
    raw = str(task.get("date") or "").strip()
    if ".." in raw:
        p0, p1 = [x.strip() for x in raw.split("..", 1)]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p0) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p1):
            return p0, p1
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw, ""
    m_dd = re.search(r"[?&](?:ddate|date)=(\d{4}-\d{2}-\d{2})\b", active_url or "")
    m_rd = re.search(r"[?&]rdate=(\d{4}-\d{2}-\d{2})\b", active_url or "")
    if m_dd:
        return m_dd.group(1), (m_rd.group(1) if m_rd else "")
    m_iso = re.search(r"(20\d{2}-\d{2}-\d{2})", active_url or "")
    if m_iso:
        return m_iso.group(1), ""
    if "," in raw:
        parts = [p.strip() for p in raw.split(",") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.strip())]
        if len(parts) == 1:
            return parts[0], ""
    return "", ""


def _resolve_task_date(task: dict[str, Any], active_url: str) -> str:
    dep_d, _ = _resolve_task_dates(task, active_url)
    return dep_d


def _host_key_for_url(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").strip().lower()
    except Exception:
        return ""


def _source_key_for_url(url: str, fallback_seller: str = "") -> str:
    low_u = str(url or "").lower()
    low_s = str(fallback_seller or "").lower()
    if "trip.com" in low_u or "trip.com" in low_s:
        return "Trip.com"
    if "google." in low_u or "google" in low_s:
        return "Google Flights"
    if "kiwi.com" in low_u or "kiwi" in low_s:
        return "Kiwi"
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host:
            parts = [p for p in host.split(".") if p and p not in ("www", "m", "en", "global", "book", "booking", "flights")]
            return ".".join(parts[-2:]) if len(parts) >= 2 else host
    except Exception:
        pass
    return fallback_seller.strip() or "Browser"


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
    ) -> tuple[dict[str, Any], str, str, int]:
        """R2 Branch A: Strictly 1 backoff retry (15-30s) ONLY on non-CAPTCHA transient timeouts/resets; NEVER retries CAPTCHA/LOGIN/403/non-transient NAV_ERROR."""
        nonlocal trip_queries_run, trip_retries_run
        last_exc: Exception | None = None
        for attempt in range(2):
            if is_trip:
                if trip_queries_run >= effective_max_trip_views:
                    return (
                        {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                        "SKIPPED_SESSION_CAP",
                        f"Trip.com L1/L2 view cap ({effective_max_trip_views}) reached before navigation.",
                        attempt,
                    )
                trip_queries_run += 1
                if attempt > 0:
                    trip_retries_run += 1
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
                    return inf, st, rsn, attempt
                # Check NAV_ERROR BEFORE ready_ok so non-transient NAV_ERROR (e.g. ERR_NAME_NOT_RESOLVED) NEVER retries!
                if st == "NAV_ERROR":
                    if any(tok in nav_err_txt.upper() for tok in _TRANSIENT_NAV_ERRS):
                        if attempt == 0:
                            _sleep_transient_backoff()
                            continue
                        return inf, "TIMEOUT_RETRY_EXHAUSTED", f"Transient network error persisted after 1 backoff retry ({rsn})", attempt
                    return inf, "FAILED", rsn, attempt
                # Completed short page without challenge markers is NOT a network timeout!
                if st == "EMPTY_PAGE" and ready_ok:
                    return inf, "FAILED", "Page completed loading with empty/minimal body (non-transient; no retry).", attempt
                is_transient_err = (not ready_ok)
                if is_transient_err and attempt == 0:
                    _sleep_transient_backoff()
                    continue
                if is_transient_err and attempt == 1:
                    return inf, "TIMEOUT_RETRY_EXHAUSTED", f"Transient page timeout/incomplete render persisted after 1 backoff retry ({rsn or 'readyState!=complete'})", attempt
                return inf, st, rsn, attempt
            except (TimeoutError, ConnectionResetError, BrokenPipeError, ConnectionAbortedError, socket.timeout) as exc:
                last_exc = exc
                if attempt == 0:
                    _sleep_transient_backoff()
                    continue
                return (
                    {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                    "TIMEOUT_RETRY_EXHAUSTED",
                    f"Transient network/page timeout persisted after 1 backoff retry: {last_exc}",
                    attempt,
                )
            except Exception as exc:
                return (
                    {"title": "", "url": nav_url, "text": "", "raw_cards": []},
                    "FAILED",
                    f"Non-transient CDP error: {exc}",
                    attempt,
                )
        return {"title": "", "url": nav_url, "text": "", "raw_cards": []}, "TIMEOUT_RETRY_EXHAUSTED", str(last_exc or "Timeout"), 1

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
    blocked_sources: set[str] = set()
    blocked_login_hosts: set[str] = set()
    captured_cards: list[dict[str, Any]] = []
    starved_followups: list[dict[str, Any]] = []
    unexecuted_starved_followups: list[dict[str, Any]] = []
    unexecuted_l3_tasks: list[dict[str, Any]] = []
    date_resolution_failed_count = 0
    matched_peer_cny_by_base_id: dict[str, float] = {}
    filtered_by_budget_count = 0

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
                p_struct = "ROUND_TRIP" if str(task_s.get("ret_date") or "").strip() else "ONE_WAY"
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
                    u_host = _host_key_for_url(active_url)
                    if src in blocked_sources:
                        _record_skip(task, "SKIPPED_SOURCE_BLOCKED", f"{src} hit CAPTCHA/anti-bot earlier")
                        continue
                    if u_host and u_host in blocked_login_hosts:
                        _record_skip(task, "SKIPPED_HOST_LOGIN_WALL", f"Host {u_host} hit LOGIN_WALL earlier (POS-scoped halt)")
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
                    info, status, reason, retries_used = _navigate_with_transient_retry(
                        ws, active_url, settle=settle_s, is_trip=(src == "Trip.com")
                    )

                    if status == "OOPS_ERROR" and task.get("url_fallback") and str(task["url_fallback"]).strip() != active_url:
                        active_url = str(task["url_fallback"])
                        fallback_used = True
                        if delay_max > 0:
                            time.sleep(1.5)
                        info, status, reason, retries_used = _navigate_with_transient_retry(
                            ws, active_url, settle=settle_s, is_trip=(src == "Trip.com")
                        )

                    p_struct = "ROUND_TRIP" if str(task.get("ret_date") or "").strip() else "ONE_WAY"
                    if status == "SKIPPED_SESSION_CAP":
                        _record_skip(task, status, reason)
                        continue

                    if status == "BLOCKED_BY_CAPTCHA":
                        blocked_sources.add(src)
                        landed_src = _source_key_for_url(str(info.get("url") or ""), src)
                        if landed_src:
                            blocked_sources.add(landed_src)
                        checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason})
                        coverage_rows.append({
                            "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                            "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                            "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1, "status": status,
                            "queried_at_utc": now_iso, "evidence": active_url, "error_detail": reason, "remediation": "Open URL manually in Chrome without automation.",
                        })
                        continue

                    if status == "LOGIN_WALL":
                        # POS/host-scoped halt: does NOT block other POS/hosts or alternate international sites
                        if u_host:
                            blocked_login_hosts.add(u_host)
                        landed_h = _host_key_for_url(str(info.get("url") or ""))
                        if landed_h:
                            blocked_login_hosts.add(landed_h)
                        checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason})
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
                        if tr_bt or tr_prep.get("has_captcha_dom"):
                            post_st, post_rsn = detect_page_status(
                                "", tr_bt, active_url, has_captcha_dom=bool(tr_prep.get("has_captcha_dom"))
                            )
                            if post_st == "BLOCKED_BY_CAPTCHA":
                                blocked_sources.add(src)
                                checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Open URL manually in Chrome without automation.",
                                })
                                continue
                            if post_st == "LOGIN_WALL":
                                if u_host:
                                    blocked_login_hosts.add(u_host)
                                checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Switch to guest/global POS or check manually.",
                                })
                                continue
                            if post_st in ("BLOCKED_BY_ACCESS_DENIED", "OOPS_ERROR"):
                                checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": post_st, "reason": post_rsn})
                                coverage_rows.append({
                                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": p_struct,
                                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used, "status": post_st,
                                    "queried_at_utc": now_iso, "evidence": active_url, "error_detail": post_rsn, "remediation": "Verify manually if needed.",
                                })
                                continue
                        if not tr_prep.get("reset_confirmed"):
                            rem_f = tr_prep.get("remaining_active_filters") or []
                            fail_rsn = f"Trip.com filter reset / Cheapest view unconfirmed ({tr_prep.get('error') or rem_f or 'missing Cheapest sort tab'}); refusing pre-reset cards as bare lowest."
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

                    eff_p_struct = "ROUND_TRIP" if ret_date else "ONE_WAY"
                    route_parts = [p.strip().upper() for p in re.split(r"<->|->|→|⇄", str(task.get("route") or "")) if p.strip()]
                    route_orig = route_parts[0] if route_parts else ""
                    route_dest = route_parts[-1] if len(route_parts) >= 2 else ""

                    parsed_cards: list[dict[str, Any]] = []
                    if status == "OK" and raw_cards and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
                        if src == "Google Flights":
                            parsed_cards = parse_google_flights_cards(raw_cards, dep_date, page_ccy)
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
                            pc["booking_url"] = active_url
                            pc["evidence_path"] = ev_path_str
                        parsed_cards = [pc for pc in parsed_cards if _card_passes_cutoffs(pc)]
                        captured_cards.extend(parsed_cards)

                    hint_text = str(info.get("card_text") or "").strip() or info.get("text", "")
                    hints = extract_fare_hints_from_text(hint_text, source=src, url=info.get("url", "") or active_url, page_currency=page_ccy) if status == "OK" else []
                    checks.append({
                        **task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason,
                        "title": info.get("title") or "", "page_currency": page_ccy, "evidence_path": ev_path_str,
                        "cards_parsed": len(parsed_cards), "raw_cards_count": len(raw_cards), "trip_sort_tabs": trip_sorts, "fare_hints": hints[:5],
                    })
                    coverage_rows.append({
                        "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": eff_p_struct,
                        "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                        "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1 + retries_used,
                        "status": "PRICED" if (status == "OK" and parsed_cards) else ("NO_FARE" if status == "OK" else status),
                        "queried_at_utc": now_iso, "evidence": ev_path_str or active_url, "error_detail": reason, "remediation": "",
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
                    info_sf, st_sf, rsn_sf, sf_retries = _navigate_with_transient_retry(ws, u_sf, settle=0.0 if delay_max <= 0 else 3.8, is_trip=False)
                    if st_sf == "BLOCKED_BY_CAPTCHA":
                        blocked_sources.add("Google Flights")
                        unexecuted_starved_followups.append({**sf, "url": u_sf, "reason": st_sf})
                        checks.append({"kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"], "date": sf_dt_disp, "url": u_sf, "status": st_sf, "reason": rsn_sf})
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
                    if raw_sf:
                        ccy_sf = detect_page_currency(info_sf.get("text", ""), url=u_sf, explicit_hint=str(info_sf.get("page_currency") or "")) or "JPY"
                        for c_sf in parse_google_flights_cards(raw_sf, sf["date"], ccy_sf):
                            c_sf["ret_date"] = sf_ret
                            c_sf["trip_type"] = sf_p_struct
                            c_sf["booking_url"] = u_sf
                            c_sf["evidence_path"] = ""
                            if _card_passes_cutoffs(c_sf):
                                captured_cards.append(c_sf)
                                parsed_sf_cnt += 1
                    checks.append({
                        "kind": "GF_STARVED_FOLLOWUP", "source": "Google Flights", "hub": sf["hub"],
                        "date": sf_dt_disp, "url": u_sf, "status": "OK", "reason": "", "cards_parsed": parsed_sf_cnt, "raw_cards_count": len(raw_sf),
                    })
                    coverage_rows.append({
                        "unit_key": f"Google Flights|CDP|STARVED:{sf['hub']}|{sf_dt_disp}", "source": "Google Flights", "purchase_structure": sf_p_struct,
                        "dep_iata": sf["hub"], "dest_scope": sf["hub"], "date_cond": sf_dt_disp, "planned": 1, "attempted": 1 + sf_retries,
                        "status": "PRICED" if parsed_sf_cnt > 0 else "NO_FARE",
                        "queried_at_utc": now_iso, "evidence": u_sf, "error_detail": "", "remediation": "",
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
                            legs_g_s.append({"leg_id": "in", "segments": [{
                                "dep_iata": c_gf["arr_iata"], "arr_iata": c_gf["dep_iata"],
                                "dep_local": f"{c_gf['ret_date']}T10:00:00", "arr_local": f"{c_gf['ret_date']}T22:00:00",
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
                                str(t_tg.get("route") or ""), plan_q, leg_hint=str(t_tg.get("leg") or ""), url=str(t_tg.get("url") or "")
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
                                str(t_tr.get("route") or ""), plan_q, leg_hint=str(t_tr.get("leg") or ""), url=str(t_tr.get("url") or "")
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
                if len(final_trip_tasks) > remaining_trip_budget:
                    for tr_ov in final_trip_tasks[remaining_trip_budget:]:
                        unexecuted_tasks.append({
                            "kind": tr_ov.get("kind"), "source": "Trip.com", "route": tr_ov.get("route"),
                            "date": tr_ov.get("date"), "url": tr_ov.get("url"), "reason": "TRUNCATED_BY_MAX_ITEMS",
                        })
                    final_trip_tasks = final_trip_tasks[:remaining_trip_budget]
                _execute_stage_tasks(final_trip_tasks, step_offset=len(gf_stage_tasks), total_n=len(gf_stage_tasks) + len(final_trip_tasks))

            # Deduplicate captured cards using full route + dep/ret/arr dates + currency + price key (R2-P1-22)
            seen_card_dedup: set[tuple[str, str, str, str, str, str, str, str, str, float]] = set()
            for idx_c, c in enumerate(captured_cards, 1):
                c_ret = str(c.get("ret_date") or "")
                dk = (
                    c["source"], c["dep_iata"], c["arr_iata"], c["dep_date"], c_ret,
                    c["dep_hm"], c["arr_hm"], c["arr_date"], c["currency"], round(float(c["price_orig"]), 2),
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
                if matched_it is not None:
                    m_id = str(matched_it.get("itinerary_id") or "")
                    if m_id and (m_id not in matched_peer_cny_by_base_id or est_cny < matched_peer_cny_by_base_id[m_id]):
                        matched_peer_cny_by_base_id[m_id] = est_cny
                    extra_itineraries.append({
                        "itinerary_id": f"br-match-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                        "dep_date": c["dep_date"], **({"return_date": c_ret} if c_ret else {}),
                        "dep_iata": c["dep_iata"], "arr_iata": c["arr_iata"],
                        "purchase_structure": matched_it.get("purchase_structure") or ("DIY2" if c["self_transfer"] else "SINGLE"),
                        "legs": json.loads(json.dumps(matched_it["legs"], ensure_ascii=False)),
                        "tickets": [{
                            "seller": c["source"], "seller_type": "METASEARCH" if c["source"] == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            **tk_bag_fields, "booking_url": c["booking_url"], "evidence_path": c.get("evidence_path") or "",
                        }],
                    })
                elif discover_new_max_cny is None or est_cny <= float(discover_new_max_cny):
                    # R2-P0-13 + P1-22: NEVER fabricate synthetic layover airports/times or 1-leg RT into ranked REFRESHED itineraries!
                    # Preserve multi-stop or unmatched RT discoveries honestly as `unverified_browser_leads` for follow-up/L3 verification.
                    if int(c.get("stops") or 0) >= 1 or bool(c_ret):
                        unverified_browser_leads.append({
                            "lead_id": f"br-lead-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['arr_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                            "source": c["source"],
                            "trip_type": "ROUND_TRIP" if c_ret else "ONE_WAY",
                            "dep_iata": c["dep_iata"], "arr_iata": c["arr_iata"],
                            "dep_date": c["dep_date"], "ret_date": c_ret,
                            "dep_hm": c["dep_hm"], "arr_hm": c["arr_hm"], "arr_date": c["arr_date"],
                            "stops": int(c.get("stops") or 0),
                            "via_iatas": list(c.get("via_iatas") or []),
                            "airline": c.get("airline") or "", "carrier_code": c.get("carrier_code") or "XX",
                            "self_transfer": bool(c.get("self_transfer")),
                            "purchase_structure": "DIY2" if c.get("self_transfer") else "UNKNOWN",
                            "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            "checked_bag_included": c.get("checked_bag"),
                            "baggage_summary": c["bag_note"],
                            "booking_url": c["booking_url"], "evidence_path": c.get("evidence_path") or "",
                            "status": "NEEDS_PHYSICAL_SCHEDULE_VERIFY",
                            "reason": "Unmatched round-trip card needs return-leg physical verification" if c_ret else "Unmatched multi-stop card lacks verified intermediate transfer schedule/flight numbers",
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
                            **tk_bag_fields, "booking_url": c["booking_url"], "evidence_path": c.get("evidence_path") or "",
                        }],
                    }
                    extra_itineraries.append(new_it)
                else:
                    filtered_by_budget_count += 1

            # Stage 3 (L3 Checkout Verification): Combine base + current-run discoveries, respect Airline->Kiwi->Trip priority,
            # true page budget (`max_l3`), same-airline >=8-10s cooldown, redirect landing-domain CAPTCHA, & ticket-scoped risks!
            l3_pool_raw = list(base_itineraries or []) + [it_x for it_x in extra_itineraries if str(it_x.get("itinerary_id") or "").startswith("br-new-")]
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
                last_l3_host_time: dict[str, float] = {}
                l3_pages_opened = 0
                l3_page_budget = int(max_l3)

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
                        l3_src = _source_key_for_url(u_tk, str(tk_orig.get("seller") or ""))
                        l3_host = _host_key_for_url(u_tk)
                        if not u_tk:
                            updated_tks.append(tk_orig)
                            continue
                        if l3_pages_opened >= l3_page_budget:
                            unexecuted_l3_tasks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx,
                                "booking_url": u_tk, "reason": f"L3_PAGE_BUDGET_REACHED({l3_page_budget})",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        if l3_src in blocked_sources:
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "SKIPPED_SOURCE_BLOCKED",
                                "reason": f"{l3_src} hit CAPTCHA/block earlier (strict unified halt)", "evidence_path": "",
                            })
                            updated_tks.append(tk_orig)
                            continue
                        if l3_host and l3_host in blocked_login_hosts:
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "status": "SKIPPED_HOST_LOGIN_WALL",
                                "reason": f"Host {l3_host} hit LOGIN_WALL earlier (POS-scoped halt)", "evidence_path": "",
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
                        l3_pages_opened += 1
                        info_l3, st_l3, rsn_l3, _ = _navigate_with_transient_retry(
                            ws, u_tk, settle=0.0 if delay_max <= 0 else 5.0, is_trip=False
                        )
                        last_l3_host_time[l3_src] = time.monotonic()
                        landed_url_l3 = str(info_l3.get("url") or u_tk)
                        landed_src_l3 = _source_key_for_url(landed_url_l3, "")
                        landed_host_l3 = _host_key_for_url(landed_url_l3)
                        if st_l3 == "BLOCKED_BY_CAPTCHA":
                            blocked_sources.add(l3_src)
                            if landed_src_l3:
                                blocked_sources.add(landed_src_l3)
                        elif st_l3 == "LOGIN_WALL":
                            if l3_host:
                                blocked_login_hosts.add(l3_host)
                            if landed_host_l3:
                                blocked_login_hosts.add(landed_host_l3)

                        # R2-P1-29b: Parse checkout text & risks ONLY when st_l3 == "OK"!
                        if st_l3 != "OK":
                            l3_checks.append({
                                "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                                "flights": fns, "booking_url": u_tk, "landed_url": landed_url_l3,
                                "status": st_l3, "reason": rsn_l3, "evidence_path": "",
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
                        l3_checks.append({
                            "itinerary_id": it_b.get("itinerary_id"), "ticket_index": tk_idx, "trigger": trig_reason,
                            "flights": fns, "booking_url": u_tk, "landed_url": landed_url_l3,
                            "status": st_l3, "reason": rsn_l3, "evidence_path": shot_l3, **parsed_l3,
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

                        l3_val = parsed_l3.get("l3_price_orig")
                        l3_ccy = str(parsed_l3.get("l3_currency") or "").strip().upper()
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
                            if parsed_l3["hidden_city"]:
                                dn = f"->{parsed_l3['hidden_city_final_dest']}" if parsed_l3["hidden_city_final_dest"] else ""
                                bag_parts.append(f"⚠甩尾弃程票(Hidden-City{dn}·严禁托运行李/仅限随身个人小包)")
                            elif parsed_l3["no_cabin_or_checked_bag"]:
                                bag_parts.append("无免费托运及标准登机箱(仅个人小包)")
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
                            bag_exp = parsed_l3.get("l3_checked_bag_explicit")
                            if bag_exp is not None:
                                tk_new["checked_bag_included"] = bool(bag_exp)
                                tk_new["checked_baggage_included"] = bool(bag_exp)
                                if bag_exp is True:
                                    tk_new.pop("requested_baggage_fee_orig", None)
                            updated_tks.append(tk_new)
                        else:
                            updated_tks.append(tk_orig)

                    if any_tk_verified:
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
                    for sib in propagate_hidden_city_to_siblings(base_itineraries or [], confirmed_hc_flights, final_dest_by_flight=hc_dest_map):
                        extra_itineraries.append(json.loads(json.dumps(sib, ensure_ascii=False)))
    finally:
        _close_isolated_tab(cdp_base, target_id)

    unexecuted_tasks_count = len(unexecuted_tasks)
    coverage_incomplete = bool(
        unexecuted_tasks_count > 0
        or unexecuted_starved_followups
        or unexecuted_explore_urls
        or unexecuted_l3_tasks
        or date_resolution_failed_count > 0
        or plan_parse_warning
    )
    run_status = "PARTIAL" if coverage_incomplete else "COMPLETED"
    cdp_audit_summary = {
        "status": run_status,
        "coverage_incomplete": coverage_incomplete,
        "tasks_available": len(all_matching_tasks),
        "tasks_planned": len(tasks),
        "unexecuted_tasks_count": unexecuted_tasks_count,
        "unexecuted_tasks": unexecuted_tasks,
        "unexecuted_starved_followups": unexecuted_starved_followups,
        "unexecuted_explore_urls": unexecuted_explore_urls,
        "unexecuted_l3_tasks": unexecuted_l3_tasks,
        "date_resolution_failed_count": date_resolution_failed_count,
        "blocked_sources": sorted(blocked_sources),
        "blocked_login_hosts": sorted(blocked_login_hosts),
        **({"plan_parse_warning": plan_parse_warning} if plan_parse_warning else {}),
    }
    return {
        "status": run_status, "run_utc": now_iso, "probe": probe,
        "tasks_available": len(all_matching_tasks), "tasks_planned": len(tasks),
        "unexecuted_tasks_count": unexecuted_tasks_count,
        "coverage_incomplete": coverage_incomplete,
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
    if isinstance(raw.get("browser_verification_plan"), dict):
        plan_obj = dict(raw["browser_verification_plan"])
        if isinstance(raw.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = raw["query"]
    elif isinstance(raw.get("browser_only_plan"), dict):
        plan_obj = dict(raw["browser_only_plan"])
        if isinstance(raw.get("query"), dict) and not isinstance(plan_obj.get("query"), dict):
            plan_obj["query"] = raw["query"]
        plan_obj.setdefault("search_mode", "browser_only")
    else:
        plan_obj = dict(raw)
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
