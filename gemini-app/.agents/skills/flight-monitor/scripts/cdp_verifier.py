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
    "unusual traffic from your computer",
    "our systems have detected unusual traffic",
    "whaleguard",
    "slide to verify",
    "please complete the security check",
    "captcha",
    "turnstile",
    "perimeterx",
    "access denied",
    "reference #18.",
    "请完成安全验证",
    "人机验证",
    "滑块验证",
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


def detect_page_status(title: str, body_text: str, url: str = "") -> tuple[str, str]:
    """Classify a rendered page into OK / OOPS_ERROR / BLOCKED_BY_CAPTCHA / LOGIN_WALL / EMPTY_PAGE."""
    hay = f"{title}\n{body_text}".lower()
    if any(p in hay for p in _CAPTCHA_PATTERNS):
        return "BLOCKED_BY_CAPTCHA", "Anti-bot CAPTCHA/WAF challenge detected (strict halt; zero bypass)."
    if any(p in hay for p in _LOGIN_WALL_PATTERNS) and len(body_text.strip()) < 1500:
        return "LOGIN_WALL", "Login wall detected (strict halt; zero credential entry)."
    if any(p in hay for p in _OOPS_PATTERNS):
        return "OOPS_ERROR", "Google Flights returned 'Oops, something went wrong' (retry with currency-free fallback URL)."
    if len(body_text.strip()) < 80:
        return "EMPTY_PAGE", "Page body too short / still loading."
    return "OK", ""


_SUPPORTED_CCY = {"JPY", "CNY", "USD", "EUR", "GBP", "HKD", "SGD", "AUD", "CAD"}
_MIN_FARE_BY_CCY = {
    "JPY": 5000.0,
    "CNY": 200.0,
    "HKD": 200.0,
    "USD": 30.0,
    "EUR": 30.0,
    "GBP": 25.0,
    "SGD": 40.0,
    "AUD": 45.0,
    "CAD": 40.0,
}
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
        min_v = _MIN_FARE_BY_CCY.get(ccy, 50.0)
        max_v = _MAX_FARE_BY_CCY.get(ccy, 200000.0)
        if val < min_v or val > max_v:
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
                r"(JP¥|CN¥|US\$|CA\$|AU\$|HK\$|S\$|€|£|¥|￥|\$|CNY|JPY|EUR|USD|GBP|HKD|SGD|AUD|CAD)\s*([0-9][0-9,]{1,7}(?:\.[0-9]{1,2})?)",
                ln,
            )
            if m_p:
                sym = m_p.group(1).upper()
                val = float(m_p.group(2).replace(",", ""))
                ccy = sym_ccy.get(sym) or (page_currency or "").strip().upper() or ("JPY" if val >= 15000.0 else "CNY")
                if _MIN_FARE_BY_CCY.get(ccy, 30.0) <= val <= _MAX_FARE_BY_CCY.get(ccy, 200000.0):
                    price_val = val
                    break
        if price_val is None or not ccy:
            continue

        stops = 0
        via_codes: list[str] = []
        is_self = any("self transfer" in ln.lower() or "自转" in ln for ln in lines)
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
    allowed_arr_iatas: set[str] | None = None,
    page_currency: str = "CNY",
) -> list[dict[str, Any]]:
    """Parse structured Trip.com `.f-info-head` cards, filtering Student/Youth fares, pinned cross-airports, and terminal suffixes."""
    out: list[dict[str, Any]] = []
    exp_dep = expected_dep_iata.strip().upper() if len(expected_dep_iata.strip()) == 3 else ""
    allow_arr = {a.strip().upper() for a in (allowed_arr_iatas or set()) if a and len(a.strip()) == 3}
    default_ccy = (page_currency or "CNY").strip().upper() or "CNY"

    for raw in raw_cards or []:
        txt = _norm_ws(raw)
        if _STUDENT_RESTRICTED_RE.search(txt):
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
        if not dep_iata or not arr_iata or (exp_dep and dep_iata != exp_dep) or (allow_arr and arr_iata not in allow_arr):
            continue

        prices: list[tuple[str, float]] = []
        for ln in lines[i2:]:
            m_p = re.search(r"\b(CNY|USD|EUR|JPY|GBP|HKD|SGD|AUD|CAD)\s*([0-9][0-9,]{1,7}(?:\.[0-9]{1,2})?)", ln)
            if m_p:
                prices.append((m_p.group(1).upper(), float(m_p.group(2).replace(",", ""))))
            else:
                m_y = re.search(r"(JP¥|CN¥|US\$|€|£|¥|￥|\$)\s*([0-9][0-9,]{1,7}(?:\.[0-9]{1,2})?)", ln)
                if m_y:
                    sym, val = m_y.group(1), float(m_y.group(2).replace(",", ""))
                    c_map = {"JP¥": "JPY", "CN¥": "CNY", "US$": "USD", "$": "USD", "€": "EUR", "£": "GBP"}
                    prices.append((c_map.get(sym, default_ccy), val))
        if not prices:
            continue
        ccy, price_val = prices[0]
        if price_val < _MIN_FARE_BY_CCY.get(ccy, 30.0):
            continue

        top_blob = " | ".join(lines[:i1])
        has_checked_bag = bool(
            re.search(r"\bIncluded\b|Checked baggage included|免费托运|含托运", top_blob, re.IGNORECASE)
            and not re.search(r"Carry-on baggage included|仅手提|无免费托运", top_blob, re.IGNORECASE)
        )
        bag_note = "Checked baggage included (Trip.com card badge)" if has_checked_bag else "Carry-on only / verify checked bag fee (Trip.com Standard Adult)"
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
    """Uncheck pre-selected Nonstop/Checked-baggage filters, click Cheapest `.sort-type`, and read `.f-info-head` cards."""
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
    except Exception:
        return {"heads": [], "sort_tabs": []}
    if settle_seconds > 0:
        time.sleep(settle_seconds)
    try:
        ev_tr = ws.call(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                    const heads = Array.from(document.querySelectorAll('.f-info-head')).map(e => (e.innerText || '').trim()).filter(t => t.length > 25 && t.length < 520);
                    const sortTabs = Array.from(document.querySelectorAll('.sort-type')).map(e => (e.innerText || '').trim());
                    window.scrollTo(0, 0);
                    return JSON.stringify({heads, sortTabs});
                })()""",
                "returnByValue": True,
            },
            timeout=10.0,
        )
        raw_val = (ev_tr.get("result") or {}).get("value")
        if isinstance(raw_val, str) and raw_val.strip():
            obj = json.loads(raw_val)
            return {"heads": list(obj.get("heads") or []), "sort_tabs": list(obj.get("sortTabs") or [])}
    except Exception:
        pass
    return {"heads": [], "sort_tabs": []}


def index_base_itineraries(base_itineraries: list[dict[str, Any]] | None, airports: dict[str, Any] | None = None) -> dict[str, Any]:
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    by_exact: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    by_utc_5m: dict[tuple[str, str, int, int], list[dict[str, Any]]] = {}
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
            by_exact.setdefault((d_iata, a_iata, d_loc[:10], d_loc[11:16], a_loc[11:16]), []).append(it)
            try:
                d_tz = segs[0].get("dep_tz") or (ap_db.get(d_iata) or {}).get("tz")
                a_tz = segs[-1].get("arr_tz") or (ap_db.get(a_iata) or {}).get("tz")
                if d_tz and a_tz:
                    du = int(parse_dt_to_utc(d_loc, d_tz).timestamp() // 300)
                    au = int(parse_dt_to_utc(a_loc, a_tz).timestamp() // 300)
                    by_utc_5m.setdefault((d_iata, a_iata, du, au), []).append(it)
            except Exception:
                pass
        tks = it.get("tickets") or []
        if tks and isinstance(tks[0], dict) and tks[0].get("booking_url"):
            by_url.setdefault(str(tks[0]["booking_url"]).strip(), it)
    return {"by_exact": by_exact, "by_utc_5m": by_utc_5m, "by_url": by_url}


def match_card_to_base(card: dict[str, Any], base_index: dict[str, Any], airports: dict[str, Any] | None = None) -> dict[str, Any] | None:
    by_exact = base_index.get("by_exact") or {}
    ek = (card["dep_iata"], card["arr_iata"], card["dep_date"], card["dep_hm"], card["arr_hm"])
    if ek in by_exact and by_exact[ek]:
        return by_exact[ek][0]
    by_utc_5m = base_index.get("by_utc_5m") or {}
    if not by_utc_5m:
        return None
    from time_gate import load_airports, parse_dt_to_utc

    ap_db = airports if airports is not None else load_airports()
    d_tz, a_tz = (ap_db.get(card["dep_iata"]) or {}).get("tz"), (ap_db.get(card["arr_iata"]) or {}).get("tz")
    if not d_tz or not a_tz:
        return None
    try:
        du = int(parse_dt_to_utc(f"{card['dep_date']}T{card['dep_hm']}:00", d_tz).timestamp() // 300)
        au = int(parse_dt_to_utc(f"{card['arr_date']}T{card['arr_hm']}:00", a_tz).timestamp() // 300)
    except Exception:
        return None
    for d_off in (0, -1, 1):
        for a_off in (0, -1, 1):
            cands = by_utc_5m.get((card["dep_iata"], card["arr_iata"], du + d_off, au + a_off))
            if cands:
                return cands[0]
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
    """Build chronological physical segments for a browser-unique card, never collapsing `stops >= 1` into fake 0-stop."""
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
        for iv in _infer_via_hubs_for_stops(dep_iata, arr_iata, stops, str(card.get("airline") or ""), ap_db):
            if iv not in eff_vias:
                eff_vias.append(iv)
            if len(eff_vias) >= stops:
                break
    if stops == 0 or not eff_vias:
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


def inspect_l3_checkout_text(text: str, *, base_price_cny: float = 0.0) -> dict[str, Any]:
    txt = text or ""
    hidden_city = bool(re.search(r"hidden[\s\-]*city|throwaway\s*ticket|finishes\s+in\s+[^,.\n]+.*?(?:layover|get\s+off)|甩尾|弃程", txt, re.IGNORECASE | re.DOTALL))
    m_hd = re.search(r"finishes\s+in\s+([^,.\n]+)", txt, re.IGNORECASE)
    hidden_dest = m_hd.group(1).strip()[:40] if m_hd else ""
    no_bag_strict = bool(re.search(r"can[’']t\s+bring\s+checked\s+or\s+cabin\s+baggage|no\s+checked\s+or\s+cabin\s+bag", txt, re.IGNORECASE))
    self_tx = bool(re.search(r"self[- ]transfer|collect\s+and\s+re-check|重新值机|重新托运", txt, re.IGNORECASE))
    l3_price: float | None = None
    m_lock = re.search(r"locked\s+price\s+of\s*(?:CNY|CN¥|[¥￥])\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", txt, re.IGNORECASE)
    if m_lock:
        l3_price = float(m_lock.group(1).replace(",", ""))
    else:
        cands_p = [float(x.replace(",", "")) for x in re.findall(r"(?:CNY|CN¥|[¥￥])\s*([0-9][0-9,]{2,6}(?:\.[0-9]{1,2})?)", txt)]
        near = [p for p in cands_p if 200 <= p <= 80000 and (base_price_cny <= 0 or abs(p - base_price_cny) / base_price_cny <= 0.45)]
        if near:
            l3_price = min(near, key=lambda p: abs(p - base_price_cny)) if base_price_cny > 0 else min(near)
    return {
        "hidden_city": hidden_city, "hidden_city_final_dest": hidden_dest,
        "no_cabin_or_checked_bag": no_bag_strict, "self_transfer_recheck": self_tx, "l3_price_cny": l3_price,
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


def _validate_navigation_url(url: str) -> str:
    """Strictly allow only http:// and https:// URLs with a non-empty host before CDP navigation."""
    raw = str(url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"Blocked malformed navigation URL: {url!r}")
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Blocked non-HTTP(S) navigation URL scheme {scheme!r}: {url!r}")
    return raw


def collect_plan_tasks(
    plan: dict[str, Any],
    *,
    scope: str = "targets",
    max_items: int = 6,
) -> list[dict[str, Any]]:
    """Build an ordered, deduplicated list of browser verification tasks (expanding multi-day GF URLs & 1:1 interleaving)."""
    seen_urls: set[str] = set()
    norm_scope = (scope or "targets").strip().lower()
    target_gf: list[dict[str, Any]] = []
    target_tr: list[dict[str, Any]] = []
    batch_gf: list[dict[str, Any]] = []
    wave_tr: list[dict[str, Any]] = []

    def _push(bucket: list[dict[str, Any]], item: dict[str, Any]) -> None:
        u = str(item.get("url") or "").strip()
        try:
            u = _validate_navigation_url(u)
        except ValueError:
            return
        fb_raw = str(item.get("url_fallback") or "").strip()
        if fb_raw:
            try:
                item = {**item, "url": u, "url_fallback": _validate_navigation_url(fb_raw)}
            except ValueError:
                item = {**item, "url": u, "url_fallback": None}
        else:
            item = {**item, "url": u}
        if u not in seen_urls:
            seen_urls.add(u)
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
                dt = str(leg_u.get("date") or leg_u.get("dep_date") or tgt.get("dep_date") or "")
                if gf_u:
                    _push(target_gf, {"kind": "GOOGLE_FLIGHTS_TARGET", "source": "Google Flights", "itinerary_id": it_id, "flights": flights, "route": route, "date": dt, "url": gf_u, "url_fallback": gf_fb or None})
                if tr_u:
                    _push(target_tr, {"kind": "TRIP_COM_TARGET", "source": "Trip.com", "itinerary_id": it_id, "flights": flights, "route": route, "date": dt, "url": tr_u, "url_fallback": None})

    if norm_scope in ("batches", "all"):
        for b_idx, b in enumerate(plan.get("google_flights_batches") or [], 1):
            bno = b.get("batch_no", b_idx)
            origins = [str(o).strip().upper() for o in (b.get("origins") or []) if str(o).strip()]
            dest_q = str(b.get("destination_query") or "")
            fb = str(b.get("google_flights_url_fallback") or "").strip()
            by_d = b.get("google_flights_urls_by_date")
            expanded_entries: list[tuple[str, str]] = []
            if isinstance(by_d, dict) and by_d:
                expanded_entries = [(str(dk).strip(), str(du).strip()) for dk, du in by_d.items() if str(du or "").strip()]
            elif isinstance(by_d, list) and by_d:
                expanded_entries = [(str(ent.get("date") or ent.get("depart_date") or "").strip(), str(ent["url"]).strip()) for ent in by_d if isinstance(ent, dict) and str(ent.get("url") or "").strip()]
            if not expanded_entries and str(b.get("google_flights_url") or "").strip():
                expanded_entries = [(",".join(b.get("dates") or []), str(b["google_flights_url"]).strip())]
            for dt_s, u_s in expanded_entries:
                _push(batch_gf, {
                    "kind": "GOOGLE_FLIGHTS_BATCH", "source": "Google Flights",
                    "itinerary_id": f"gf-batch-{bno}-{dt_s or 'all'}", "batch_no": bno,
                    "origins": origins, "destination_query": dest_q, "flights": [],
                    "route": f"{','.join(origins)}->{dest_q}", "date": dt_s, "url": u_s, "url_fallback": fb or None,
                })

    if norm_scope in ("trip", "all"):
        for tr_idx, tr in enumerate(plan.get("trip_com_interleaved_schedule") or [], 1):
            u = str(tr.get("trip_com_url") or "").strip()
            hub = str(tr.get("hub") or "").strip().upper()
            if u:
                _push(wave_tr, {
                    "kind": "TRIP_COM_WAVE", "source": "Trip.com", "itinerary_id": f"trip-{hub or tr_idx}",
                    "hub": hub, "flights": [], "route": str(tr.get("route") or ""),
                    "date": str(tr.get("best_date") or ""), "url": u, "url_fallback": None,
                })

    tasks: list[dict[str, Any]] = []
    gf_all, tr_all = target_gf + batch_gf, target_tr + wave_tr
    if norm_scope == "all":
        for i in range(max(len(gf_all), len(tr_all))):
            if i < len(gf_all):
                tasks.append(gf_all[i])
            if i < len(tr_all):
                tasks.append(tr_all[i])
    else:
        tasks.extend(gf_all + tr_all)
    return tasks[:max_items]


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
    safe_url = _validate_navigation_url(url)
    ws.call("Page.navigate", {"url": safe_url}, timeout=page_timeout)
    deadline = time.monotonic() + float(page_timeout)
    ready = False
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
                "  return JSON.stringify({title: document.title || '', url: location.href || '', text: bodyText.slice(0, 24000), card_text: cardText.slice(0, 16000), raw_cards: rawCards.slice(0, 320), page_currency: pageCurrency});"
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


def _resolve_task_date(task: dict[str, Any], active_url: str) -> str:
    dep_date = str(task.get("date") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
        return dep_date
    if "," in dep_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date.split(",", 1)[0].strip()):
        return dep_date.split(",", 1)[0].strip()
    m_dt = re.search(r"(?:ddate=|date=|20\d{2}-\d{2}-\d{2})", active_url or "")
    if m_dt:
        m_iso = re.search(r"(20\d{2}-\d{2}-\d{2})", active_url or "")
        return m_iso.group(1) if m_iso else ""
    return ""


def run_cdp_verification(
    plan: dict[str, Any],
    *,
    cdp_url: str = "http://127.0.0.1:9222",
    scope: str = "targets",
    max_items: int = 6,
    sources: list[str] | None = None,
    evidence_dir: Path | None = None,
    delay_min: float = 3.0,
    delay_max: float = 6.0,
    page_timeout: float = 30.0,
    interactive: bool = False,
    max_trip_queries: int = 24,
    base_itineraries: list[dict[str, Any]] | None = None,
    discover_new_max_cny: float = 4500.0,
    starvation_followup: bool = True,
    verify_l3: bool = False,
    max_l3: int = 6,
) -> dict[str, Any]:
    """Execute slow-paced read-only card-level verification (+ optional L3 checkout audit) against local Chrome CDP."""
    from time_gate import load_airports, parse_dt_to_utc

    plan_q = plan.get("query") if isinstance(plan.get("query"), dict) else {}
    dep_after_local_cdp = str(plan_q.get("depart_after_local") or "").strip()
    dep_after_tz_cdp = str(plan_q.get("depart_after_tz") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    dep_cutoff_utc_cdp: datetime | None = None
    if dep_after_local_cdp:
        try:
            dep_cutoff_utc_cdp = parse_dt_to_utc(dep_after_local_cdp, dep_after_tz_cdp)
        except Exception:
            dep_cutoff_utc_cdp = None

    cdp_base = cdp_url.rstrip("/")
    probe = probe_cdp(cdp_base)
    if not probe.get("ok"):
        return {"status": "CDP_UNAVAILABLE", "probe": probe, "checks": [], "l3_checks": [], "extra_payload": {"itineraries": [], "coverage": []}}
    cdp_base = str(probe.get("cdp_url") or cdp_base).rstrip("/")

    tasks = collect_plan_tasks(plan, scope=scope, max_items=max_items * 2 if sources else max_items)
    if sources:
        norm_srcs = {s.strip().lower().replace("-", "_").replace(".", "_").replace(" ", "_") for s in sources if s.strip()}
        tasks = [t for t in tasks if str(t.get("source") or "").strip().lower().replace("-", "_").replace(".", "_").replace(" ", "_") in norm_srcs][:max_items]
    if evidence_dir is not None:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        try:
            from evidence_compressor import write_evidence_marker
            write_evidence_marker(evidence_dir)
        except Exception:
            pass

    airports = load_airports()
    base_index = index_base_itineraries(base_itineraries, airports=airports)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    checks: list[dict[str, Any]] = []
    l3_checks: list[dict[str, Any]] = []
    extra_itineraries: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    blocked_sources: set[str] = set()
    trip_queries_run = 0
    captured_cards: list[dict[str, Any]] = []
    starved_followups: list[dict[str, Any]] = []
    matched_peer_cny_by_base_id: dict[str, float] = {}

    target_id = ""
    try:
        target_id, ws_url = _create_isolated_tab(cdp_base)
        with CDPWebSocket(ws_url, timeout=page_timeout) as ws:
            ws.call("Page.enable")
            ws.call("Runtime.enable")
            for idx, task in enumerate(tasks):
                src = str(task.get("source") or "Browser")
                if src in blocked_sources:
                    checks.append({**task, "status": "SKIPPED_SOURCE_BLOCKED", "reason": f"{src} hit CAPTCHA/block earlier"})
                    continue
                if src == "Trip.com" and trip_queries_run >= max_trip_queries:
                    checks.append({**task, "status": "SKIPPED_SESSION_CAP", "reason": f"Trip.com L1/L2 continuous query cap ({max_trip_queries}) reached (session decoupling guard)."})
                    continue
                if idx > 0 and delay_max > 0:
                    time.sleep(random.uniform(max(0.0, float(delay_min)), max(float(delay_min), float(delay_max))))
                try:
                    sys.stderr.write(f"[flight-monitor] verify-cdp {idx+1}/{len(tasks)} {src} {task.get('route')} {task.get('date')}\n")
                    sys.stderr.flush()
                except Exception:
                    pass

                active_url = str(task["url"])
                fallback_used = False
                info = _navigate_and_inspect(ws, active_url, page_timeout=page_timeout, settle_seconds=0.0 if delay_max <= 0 else 4.0)
                status, reason = detect_page_status(info.get("title", ""), info.get("text", ""), info.get("url", ""))
                if src == "Trip.com":
                    trip_queries_run += 1

                if status == "OOPS_ERROR" and task.get("url_fallback"):
                    active_url = str(task["url_fallback"])
                    fallback_used = True
                    if delay_max > 0:
                        time.sleep(1.5)
                    info = _navigate_and_inspect(ws, active_url, page_timeout=page_timeout, settle_seconds=0.0 if delay_max <= 0 else 4.0)
                    status, reason = detect_page_status(info.get("title", ""), info.get("text", ""), info.get("url", ""))

                if status == "BLOCKED_BY_CAPTCHA" and interactive and sys.stdin.isatty():
                    print(f"[verify-cdp] CAPTCHA detected on {src} ({task.get('route')}). Solve manually or press 's' to skip: ", file=sys.stderr)
                    if input().strip().lower() != "s":
                        info = _navigate_and_inspect(ws, active_url, page_timeout=page_timeout, settle_seconds=2.0)
                        status, reason = detect_page_status(info.get("title", ""), info.get("text", ""), info.get("url", ""))

                if status in ("BLOCKED_BY_CAPTCHA", "LOGIN_WALL"):
                    blocked_sources.add(src)
                    checks.append({**task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason})
                    coverage_rows.append({
                        "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": "ONE_WAY",
                        "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                        "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1, "status": status,
                        "queried_at_utc": now_iso, "evidence": active_url, "error_detail": reason, "remediation": "Open URL manually in Chrome without automation.",
                    })
                    continue

                raw_cards = list(info.get("raw_cards") or []) if isinstance(info.get("raw_cards"), list) else []
                trip_sorts: list[str] = []
                if status == "OK" and src == "Trip.com":
                    tr_prep = _prepare_trip_com_cheapest_view(ws, settle_seconds=0.0 if delay_max <= 0 else 2.2)
                    if tr_prep.get("heads"):
                        raw_cards = list(tr_prep["heads"])
                    trip_sorts = list(tr_prep.get("sort_tabs") or [])

                ev_path_str = ""
                if status == "OK" and evidence_dir is not None:
                    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{idx+1:02d}_{src}_{task.get('route')}_{task.get('date')}").strip("_")
                    ev_path_str = _capture_screenshot_png(ws, evidence_dir / f"{safe_id}.png", page_timeout=page_timeout, full_page=True)

                page_ccy = detect_page_currency(info.get("text", ""), url=info.get("url", "") or active_url, explicit_hint=str(info.get("page_currency") or ""))
                if not page_ccy and src == "Google Flights" and raw_cards:
                    yen_nums = [float(m.replace(",", "")) for m in re.findall(r"[¥￥]\s*([0-9][0-9,]{2,7})", "\n".join(raw_cards[:20]))]
                    if yen_nums:
                        page_ccy = "JPY" if sorted(yen_nums)[len(yen_nums) // 2] >= 15000.0 else "CNY"

                dep_date = _resolve_task_date(task, active_url)
                route_parts = [p.strip().upper() for p in str(task.get("route") or "").split("->")]
                route_orig = route_parts[0] if route_parts else ""
                expected_hub = str(task.get("hub") or (route_orig if len(route_orig) == 3 else "")).strip().upper()

                parsed_cards: list[dict[str, Any]] = []
                if status == "OK" and raw_cards and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
                    if src == "Google Flights":
                        parsed_cards = parse_google_flights_cards(raw_cards, dep_date, page_ccy)
                        batch_origins = list(task.get("origins") or [])
                        if starvation_followup and len(raw_cards) >= 295 and len(batch_origins) > 1:
                            for h_code in batch_origins:
                                cnt_h = sum(1 for c in parsed_cards if c["dep_iata"] == h_code)
                                if cnt_h <= 10:
                                    starved_followups.append({
                                        "hub": h_code, "date": dep_date,
                                        "destination_query": str(task.get("destination_query") or (route_parts[-1] if len(route_parts) >= 2 else "")),
                                        "batch_no": task.get("batch_no", 0), "count": cnt_h,
                                    })
                    else:
                        parsed_cards = parse_trip_com_cards(raw_cards, dep_date, expected_dep_iata=expected_hub, page_currency=page_ccy or "CNY")
                    for pc in parsed_cards:
                        pc["booking_url"] = active_url
                        pc["evidence_path"] = ev_path_str
                    if dep_cutoff_utc_cdp is not None:
                        kept_pc: list[dict[str, Any]] = []
                        for pc in parsed_cards:
                            try:
                                d_ap_c = str(pc.get("dep_iata") or "").strip().upper()
                                d_tz_c = ((airports.get(d_ap_c) or {}).get("tz") if d_ap_c else None) or dep_after_tz_cdp
                                d_u_c = parse_dt_to_utc(f"{pc['dep_date']}T{pc['dep_hm']}:00", d_tz_c)
                                if d_u_c < dep_cutoff_utc_cdp:
                                    continue
                            except Exception:
                                pass
                            kept_pc.append(pc)
                        parsed_cards = kept_pc
                    captured_cards.extend(parsed_cards)

                hint_text = str(info.get("card_text") or "").strip() or info.get("text", "")
                hints = extract_fare_hints_from_text(hint_text, source=src, url=info.get("url", "") or active_url, page_currency=page_ccy) if status == "OK" else []
                checks.append({
                    **task, "active_url": active_url, "fallback_used": fallback_used, "status": status, "reason": reason,
                    "title": info.get("title") or "", "page_currency": page_ccy, "evidence_path": ev_path_str,
                    "cards_parsed": len(parsed_cards), "raw_cards_count": len(raw_cards), "trip_sort_tabs": trip_sorts, "fare_hints": hints[:5],
                })
                coverage_rows.append({
                    "unit_key": f"{src}|CDP|{task.get('route')}|{task.get('date')}", "source": src, "purchase_structure": "ONE_WAY",
                    "dep_iata": str(task.get("route") or "").split("->")[0][:3], "dest_scope": str(task.get("route") or "").split("->")[-1][:3],
                    "date_cond": str(task.get("date") or ""), "planned": 1, "attempted": 1,
                    "status": "PRICED" if (status == "OK" and (parsed_cards or hints)) else ("NO_FARE" if status == "OK" else status),
                    "queried_at_utc": now_iso, "evidence": ev_path_str or active_url, "error_detail": reason, "remediation": "",
                })
                if status == "OK" and not raw_cards and not parsed_cards and hints and task.get("flights"):
                    best_h = hints[0]
                    dep_iata_fb = route_parts[0][:3] if route_parts and route_parts[0] else ""
                    arr_iata_fb = route_parts[-1][:3] if len(route_parts) >= 2 and route_parts[-1] else ""
                    it_entry: dict[str, Any] = {
                        "itinerary_id": f"cdp-{idx+1:02d}-{re.sub(r'[^a-z0-9]+', '-', src.lower()).strip('-')}",
                        "purchase_structure": "SINGLE",
                        "flights": list(task["flights"]),
                        "tickets": [{
                            "seller": src, "seller_type": "METASEARCH" if src == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": best_h["currency"], "price_orig": best_h["price_orig"],
                            "baggage_summary": "Verify on booking page (CDP L1/L2 capture)", "checked_baggage_included": False,
                            "booking_url": active_url, "evidence_path": ev_path_str,
                        }],
                    }
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dep_date):
                        it_entry["dep_date"] = dep_date
                    if dep_iata_fb:
                        it_entry["dep_iata"] = dep_iata_fb
                    if arr_iata_fb:
                        it_entry["arr_iata"] = arr_iata_fb
                    extra_itineraries.append(it_entry)

            if starved_followups and "Google Flights" not in blocked_sources:
                import search_engine as se

                seen_sf: set[tuple[str, str]] = set()
                for sf in starved_followups:
                    sf_k = (sf["hub"], sf["date"])
                    dest_q = str(sf.get("destination_query") or "").strip()
                    if sf_k in seen_sf or not dest_q or len(seen_sf) >= 6:
                        continue
                    seen_sf.add(sf_k)
                    if delay_max > 0:
                        time.sleep(max(1.5, float(delay_min)))
                    u_sf = se.build_google_flights_url([{"origin": sf["hub"], "destination": dest_q, "date": sf["date"]}], currency=None, tfu="EgoIABABGAAgAigB")
                    info_sf = _navigate_and_inspect(ws, u_sf, page_timeout=page_timeout, settle_seconds=0.0 if delay_max <= 0 else 3.8)
                    st_sf, _ = detect_page_status(info_sf.get("title", ""), info_sf.get("text", ""), info_sf.get("url", ""))
                    raw_sf = list(info_sf.get("raw_cards") or []) if isinstance(info_sf.get("raw_cards"), list) else []
                    if st_sf == "OK" and raw_sf:
                        ccy_sf = detect_page_currency(info_sf.get("text", ""), url=u_sf, explicit_hint=str(info_sf.get("page_currency") or "")) or "JPY"
                        for c_sf in parse_google_flights_cards(raw_sf, sf["date"], ccy_sf):
                            c_sf["booking_url"] = u_sf
                            c_sf["evidence_path"] = ""
                            captured_cards.append(c_sf)

            seen_card_dedup: set[tuple[str, str, str, str, str, str, float]] = set()
            for idx_c, c in enumerate(captured_cards, 1):
                dk = (c["source"], c["dep_iata"], c["arr_iata"], c["dep_date"], c["dep_hm"], c["arr_hm"], round(float(c["price_orig"]), 2))
                if dk in seen_card_dedup:
                    continue
                seen_card_dedup.add(dk)
                est_cny = float(c["price_orig"]) * _APPROX_TO_CNY.get(c["currency"], 7.25)
                matched_it = match_card_to_base(c, base_index, airports=airports) if base_itineraries else None
                if matched_it is not None:
                    m_id = str(matched_it.get("itinerary_id") or "")
                    if m_id and (m_id not in matched_peer_cny_by_base_id or est_cny < matched_peer_cny_by_base_id[m_id]):
                        matched_peer_cny_by_base_id[m_id] = est_cny
                    extra_itineraries.append({
                        "itinerary_id": f"br-match-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                        "purchase_structure": matched_it.get("purchase_structure") or ("DIY2" if c["self_transfer"] else "SINGLE"),
                        "legs": json.loads(json.dumps(matched_it["legs"], ensure_ascii=False)),
                        "tickets": [{
                            "seller": c["source"], "seller_type": "METASEARCH" if c["source"] == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            "checked_bag_included": bool(c["checked_bag"]), "checked_baggage_included": bool(c["checked_bag"]),
                            "baggage_summary": c["bag_note"], "booking_url": c["booking_url"], "evidence_path": c.get("evidence_path") or "",
                        }],
                    })
                elif est_cny <= float(discover_new_max_cny):
                    segs_new = build_browser_discovered_segments(c, airports=airports)
                    if not segs_new:
                        continue
                    clean_al = str(c.get("airline") or "").strip()
                    if len(clean_al) < 2 or clean_al == "Airline" or re.fullmatch(r"[\s–\-—·•|/+0-9,.:]+", clean_al):
                        clean_al = ""
                    new_seller_lbl = f"{c['source']} ({clean_al})" if clean_al else c["source"]
                    new_it: dict[str, Any] = {
                        "itinerary_id": f"br-new-{idx_c:04d}-{c['source'][:2].lower()}-{c['dep_iata'].lower()}-{c['dep_date'].replace('-', '')}",
                        "purchase_structure": "DIY2" if (c["self_transfer"] or int(c["stops"]) >= 2) else "SINGLE",
                        "legs": [{"segments": segs_new}],
                        "note": f"Browser discovery ({new_seller_lbl} · {c['stops']} stop(s))",
                        "tickets": [{
                            "seller": new_seller_lbl, "seller_type": "METASEARCH" if c["source"] == "Google Flights" else "OTA",
                            "verification_tier": "REFRESHED", "currency": c["currency"], "price_orig": str(c["price_orig"]),
                            "checked_bag_included": bool(c["checked_bag"]), "checked_baggage_included": bool(c["checked_bag"]),
                            "baggage_summary": c["bag_note"], "booking_url": c["booking_url"], "evidence_path": c.get("evidence_path") or "",
                        }],
                    }
                    if int(c["stops"]) >= 1:
                        new_it["visa_alt_tag"] = "⚠浏览器补抓方案(下单前请点击直链核实具体中转机场过境签与行李直挂)"
                    extra_itineraries.append(new_it)

            if verify_l3 and base_itineraries and int(max_l3) > 0:
                def _base_est_cny(it_b: dict[str, Any]) -> float:
                    tot = 0.0
                    for tk in it_b.get("tickets") or []:
                        try:
                            tot += float(str(tk.get("price_orig") or 0).replace(",", "")) * _APPROX_TO_CNY.get(str(tk.get("currency") or "CNY").strip().upper(), 7.25)
                        except Exception:
                            return 999999.0
                    return tot if tot > 0 else 999999.0

                def _passes_dep_cutoff(it_b: dict[str, Any]) -> bool:
                    if dep_cutoff_utc_cdp is None:
                        return True
                    try:
                        s0_b = ((it_b.get("legs") or [{}])[0].get("segments") or [{}])[0]
                        dl_b = str(s0_b.get("dep_local") or "").strip()
                        if not dl_b:
                            return True
                        da_b = str(s0_b.get("dep_iata") or "").strip().upper()
                        dtz_b = s0_b.get("dep_tz") or ((airports.get(da_b) or {}).get("tz") if da_b else None) or dep_after_tz_cdp
                        return parse_dt_to_utc(dl_b, dtz_b) >= dep_cutoff_utc_cdp
                    except Exception:
                        return True

                base_sorted = [it_b for it_b in sorted(base_itineraries, key=_base_est_cny) if _passes_dep_cutoff(it_b)]
                l3_cands: list[tuple[dict[str, Any], str]] = []
                seen_l3_u: set[str] = set()
                for it_b in base_sorted:
                    iid_b = str(it_b.get("itinerary_id") or "")
                    peer_cny = matched_peer_cny_by_base_id.get(iid_b)
                    b_cny = _base_est_cny(it_b)
                    u_b = str(((it_b.get("tickets") or [{}])[0]).get("booking_url") or "").strip()
                    try:
                        u_b = _validate_navigation_url(u_b) if u_b else ""
                    except ValueError:
                        u_b = ""
                    if u_b and u_b not in seen_l3_u and peer_cny and peer_cny > 0 and (peer_cny - b_cny) >= 1500.0 and ((peer_cny - b_cny) / peer_cny) > 0.45:
                        if "trip.com" in u_b.lower() and trip_queries_run >= max_trip_queries:
                            continue
                        seen_l3_u.add(u_b)
                        l3_cands.append((it_b, "OUTLIER_GT_45PCT"))
                        if len(l3_cands) >= int(max_l3):
                            break
                for it_b in base_sorted:
                    if len(l3_cands) >= int(max_l3):
                        break
                    u_b = str(((it_b.get("tickets") or [{}])[0]).get("booking_url") or "").strip()
                    try:
                        u_b = _validate_navigation_url(u_b) if u_b else ""
                    except ValueError:
                        u_b = ""
                    if u_b and u_b not in seen_l3_u and not ("trip.com" in u_b.lower() and trip_queries_run >= max_trip_queries):
                        seen_l3_u.add(u_b)
                        l3_cands.append((it_b, "TOP_LOWEST"))

                confirmed_hc_flights: set[tuple[str, str]] = set()
                hc_dest_map: dict[tuple[str, str], str] = {}
                for l3_i, (it_b, trig_reason) in enumerate(l3_cands, 1):
                    u_b = str(it_b["tickets"][0].get("booking_url") or "").strip()
                    if delay_max > 0:
                        time.sleep(max(1.5, float(delay_min)))
                    info_l3 = _navigate_and_inspect(ws, u_b, page_timeout=page_timeout, settle_seconds=0.0 if delay_max <= 0 else 5.0)
                    st_l3, rsn_l3 = detect_page_status(info_l3.get("title", ""), info_l3.get("text", ""), info_l3.get("url", ""))
                    b_cny = _base_est_cny(it_b)
                    parsed_l3 = inspect_l3_checkout_text(info_l3.get("text") or "", base_price_cny=b_cny if b_cny < 900000 else 0.0)
                    segs_b = [s for leg in (it_b.get("legs") or []) for s in (leg.get("segments") or [])]
                    fns = "_".join(str(s.get("operating_flight_no") or s.get("flight_no") or "") for s in segs_b)[:28]
                    shot_l3 = ""
                    if st_l3 == "OK" and evidence_dir is not None:
                        safe_l3 = re.sub(r"[^A-Za-z0-9_-]+", "_", f"l3_{l3_i:02d}_{it_b.get('itinerary_id', 'it')}_{fns}").strip("_")
                        shot_l3 = _capture_screenshot_png(ws, evidence_dir / f"{safe_l3}.png", page_timeout=page_timeout, full_page=True)
                    l3_checks.append({"itinerary_id": it_b.get("itinerary_id"), "trigger": trig_reason, "flights": fns, "booking_url": u_b, "status": st_l3, "reason": rsn_l3, "evidence_path": shot_l3, **parsed_l3})
                    if parsed_l3["hidden_city"] and "kiwi" in str(it_b["tickets"][0].get("seller") or "").lower():
                        for s_b in segs_b:
                            fno_b = re.sub(r"[^A-Z0-9]", "", str(s_b.get("operating_flight_no") or s_b.get("flight_no") or "").upper())
                            dd_b = str(s_b.get("dep_local") or "")[:10]
                            if fno_b and dd_b:
                                confirmed_hc_flights.add((fno_b, dd_b))
                                if parsed_l3["hidden_city_final_dest"]:
                                    hc_dest_map[(fno_b, dd_b)] = parsed_l3["hidden_city_final_dest"]
                    if st_l3 == "OK" and parsed_l3["l3_price_cny"] is not None:
                        bag_parts: list[str] = []
                        if parsed_l3["hidden_city"]:
                            dn = f"->{parsed_l3['hidden_city_final_dest']}" if parsed_l3["hidden_city_final_dest"] else ""
                            bag_parts.append(f"⚠甩尾弃程票(Hidden-City{dn}·严禁托运行李/仅限随身个人小包)")
                        elif parsed_l3["no_cabin_or_checked_bag"]:
                            bag_parts.append("无免费托运及标准登机箱(仅个人小包)")
                        else:
                            bag_parts.append(str(it_b["tickets"][0].get("baggage_summary") or "Carry-on (L3 verified)"))
                        if parsed_l3["self_transfer_recheck"]:
                            bag_parts.append("中转自转需重新值机/托运")
                        legs_l3 = json.loads(json.dumps(it_b["legs"], ensure_ascii=False))
                        if parsed_l3["self_transfer_recheck"]:
                            for lg_c in legs_l3:
                                for sg_c in (lg_c.get("segments") or [])[:-1]:
                                    sg_c["baggage_recheck_required"] = True
                        is_hc_nb = bool(parsed_l3["hidden_city"] or parsed_l3["no_cabin_or_checked_bag"])
                        has_bag_l3 = False if is_hc_nb else bool(it_b["tickets"][0].get("checked_bag_included") or it_b["tickets"][0].get("checked_baggage_included"))
                        extra_itineraries.append({
                            "itinerary_id": f"l3-verified-{l3_i:02d}-{it_b.get('itinerary_id', 'it')}",
                            "purchase_structure": it_b.get("purchase_structure") or "SINGLE",
                            "hidden_city": bool(parsed_l3["hidden_city"]),
                            "legs": legs_l3,
                            "tickets": [{
                                "seller": f"{it_b['tickets'][0].get('seller', 'OTA')} [L3预订页实核]",
                                "seller_type": it_b["tickets"][0].get("seller_type") or "OTA",
                                "verification_tier": "BOOKING_CHECKED" if shot_l3 else "REFRESHED",
                                "currency": "CNY", "price_orig": f"{float(parsed_l3['l3_price_cny']):.2f}",
                                "hidden_city": bool(parsed_l3["hidden_city"]),
                                "checked_bag_included": has_bag_l3, "checked_baggage_included": has_bag_l3,
                                "baggage_summary": "；".join(bag_parts), "booking_url": u_b, "evidence_path": shot_l3,
                            }],
                        })
                if confirmed_hc_flights:
                    for sib in propagate_hidden_city_to_siblings(base_itineraries, confirmed_hc_flights, final_dest_by_flight=hc_dest_map):
                        extra_itineraries.append(json.loads(json.dumps(sib, ensure_ascii=False)))
    finally:
        _close_isolated_tab(cdp_base, target_id)

    return {
        "status": "COMPLETED", "run_utc": now_iso, "probe": probe,
        "tasks_planned": len(tasks), "checks_completed": len(checks),
        "cards_captured": len(captured_cards), "starved_followups_triggered": len(starved_followups),
        "l3_checks_completed": len(l3_checks), "blocked_sources": sorted(blocked_sources),
        "trip_queries_run": trip_queries_run, "checks": checks, "l3_checks": l3_checks,
        "extra_payload": {"run_utc": now_iso, "itineraries": extra_itineraries, "coverage": coverage_rows},
    }


def verify_from_plan(
    *,
    plan_path: str | None = None,
    output_path: str | None = None,
    evidence_dir: str | None = None,
    cdp_url: str = "http://127.0.0.1:9222",
    max_targets: int = 12,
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
    discover_new_max_cny: float = 4500.0,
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
    else:
        plan_obj = raw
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
