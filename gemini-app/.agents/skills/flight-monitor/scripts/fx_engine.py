"""Deterministic FX snapshot fetcher and exact Decimal conversion engine.

Sources in strict priority order:
1. CFETS (中国货币网 人民币汇率中间价)
2. ECB official daily XML (欧洲央行 欧元参考汇率 同表交叉换算)
3. BOC (中国银行 外汇牌价 中行折算价, explicitly per-100-unit)
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import json
from pathlib import Path
import re
from typing import Any

CFETS_JSON_URL = "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr.json"
CFETS_PAGE_URL = "https://www.chinamoney.com.cn/chinese/bkccpr/"
ECB_XML_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ECB_PAGE_URL = "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
BOC_WHPJ_URL = "https://www.boc.cn/sourcedb/whpj/"

BOC_NAME_TO_ISO: dict[str, str] = {
    "港币": "HKD",
    "美元": "USD",
    "欧元": "EUR",
    "日元": "JPY",
    "英镑": "GBP",
    "新加坡元": "SGD",
    "澳大利亚元": "AUD",
    "加拿大元": "CAD",
    "瑞士法郎": "CHF",
    "韩国元": "KRW",
    "泰国铢": "THB",
    "马来西亚林吉特": "MYR",
    "新西兰元": "NZD",
    "阿联酋迪拉姆": "AED",
    "土耳其里拉": "TRY",
    "瑞典克朗": "SEK",
    "挪威克朗": "NOK",
    "丹麦克朗": "DKK",
    "捷克克朗": "CZK",
    "匈牙利福林": "HUF",
    "波兰兹罗提": "PLN",
    "沙特里亚尔": "SAR",
    "卡塔尔里亚尔": "QAR",
    "澳门元": "MOP",
    "新台币": "TWD",
    "印度卢比": "INR",
    "印尼卢比": "IDR",
    "菲律宾比索": "PHP",
    "巴西里亚尔": "BRL",
    "南非兰特": "ZAR",
    "俄罗斯卢布": "RUB",
}

RATE_QUANT = Decimal("0.00000001")
CNY_DISPLAY_QUANT = Decimal("0.01")

_CFETS_LEG_RE = re.compile(r"(\d*)([A-Z]{3})")
_BOC_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", flags=re.S | re.I)
_BOC_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", flags=re.S | re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class FxRate:
    currency: str
    rate_to_cny: str  # Exact Decimal string for lossless JSON/SQLite serialization
    source_name: str
    source_url: str
    quote_unit: str
    quote_direction: str
    data_date: str
    published_at: str
    fetched_at_utc: str
    conversion_path: str
    raw_value: str
    fallback_reason: str = ""

    def rate_decimal(self) -> Decimal:
        return Decimal(self.rate_to_cny)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _quantize_rate(val: Decimal) -> str:
    q = val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    s = format(q, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def cny_identity_rate(fetched_at_utc: str | None = None) -> FxRate:
    now_iso = fetched_at_utc or _utc_now_iso()
    return FxRate(
        currency="CNY",
        rate_to_cny="1",
        source_name="IDENTITY",
        source_url="N/A",
        quote_unit="1",
        quote_direction="CNY_TO_CNY",
        data_date=now_iso[:10],
        published_at=now_iso,
        fetched_at_utc=now_iso,
        conversion_path="1 CNY = 1 CNY",
        raw_value="1",
    )


def parse_cfets_json(
    raw_bytes: bytes,
    target_currencies: set[str],
    fetched_at_utc: str | None = None,
) -> dict[str, FxRate]:
    """Parse CFETS ccpr.json into per-1-unit CNY rates."""
    now_iso = fetched_at_utc or _utc_now_iso()
    payload = json.loads(raw_bytes.decode("utf-8"))
    data_section = payload.get("data") or {}
    last_date = str(data_section.get("lastDate") or "")
    data_date = last_date[:10] if len(last_date) >= 10 else ""
    records = payload.get("records") or []
    result: dict[str, FxRate] = {}

    for rec in records:
        pair = str(rec.get("vrtEName") or "").strip().upper()
        price_str = str(rec.get("price") or "").strip()
        if not pair or not price_str or "/" not in pair:
            continue
        try:
            price = Decimal(price_str)
            if not price.is_finite() or price <= 0:
                continue
        except Exception:
            continue

        left, right = pair.split("/", 1)
        m_left = _CFETS_LEG_RE.fullmatch(left)
        m_right = _CFETS_LEG_RE.fullmatch(right)
        if not m_left or not m_right:
            continue

        left_unit = Decimal(m_left.group(1) or "1")
        left_ccy = m_left.group(2)
        right_unit = Decimal(m_right.group(1) or "1")
        right_ccy = m_right.group(2)
        if left_unit <= 0 or right_unit <= 0:
            continue

        if right_ccy == "CNY" and left_ccy in target_currencies:
            # left_unit of left_ccy = price CNY -> 1 left_ccy = price / left_unit CNY
            rate = price / left_unit
            result[left_ccy] = FxRate(
                currency=left_ccy,
                rate_to_cny=_quantize_rate(rate),
                source_name="CFETS_CNY",
                source_url=CFETS_PAGE_URL,
                quote_unit=str(left_unit),
                quote_direction=f"{left}/{right}",
                data_date=data_date,
                published_at=last_date,
                fetched_at_utc=now_iso,
                conversion_path=f"{price} CNY / {left_unit} {left_ccy}",
                raw_value=price_str,
            )
        elif left_ccy == "CNY" and right_ccy in target_currencies:
            # left_unit CNY = price * right_unit of right_ccy -> 1 right_ccy = left_unit / (price * right_unit) CNY
            rate = left_unit / (price * right_unit)
            result[right_ccy] = FxRate(
                currency=right_ccy,
                rate_to_cny=_quantize_rate(rate),
                source_name="CFETS_CNY",
                source_url=CFETS_PAGE_URL,
                quote_unit=str(left_unit),
                quote_direction=f"{left}/{right} (INVERSE)",
                data_date=data_date,
                published_at=last_date,
                fetched_at_utc=now_iso,
                conversion_path=f"{left_unit} / ({price} * {right_unit})",
                raw_value=price_str,
            )

    return result


def parse_ecb_xml(
    xml_bytes: bytes,
    target_currencies: set[str],
    fetched_at_utc: str | None = None,
    fallback_reason: str = "",
) -> dict[str, FxRate]:
    """Parse ECB daily XML and cross-convert via same-date EUR->CNY rate."""
    import xml.etree.ElementTree as ET

    if len(xml_bytes) > MAX_FX_RESPONSE_BYTES:
        raise ValueError(f"FX XML payload exceeded safety cap ({MAX_FX_RESPONSE_BYTES} bytes)")
    if re.search(rb"<!(?:DOCTYPE|ENTITY)\b", xml_bytes, re.I):
        raise ValueError("Refusing XML payload containing DOCTYPE/ENTITY declaration")

    now_iso = fetched_at_utc or _utc_now_iso()
    root = ET.fromstring(xml_bytes)

    data_date = ""
    eur_rates: dict[str, Decimal] = {}
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag != "Cube":
            continue
        if "time" in elem.attrib:
            data_date = elem.attrib["time"]
        if "currency" in elem.attrib and "rate" in elem.attrib:
            try:
                val = Decimal(elem.attrib["rate"])
                if val.is_finite() and val > 0:
                    eur_rates[elem.attrib["currency"].upper()] = val
            except InvalidOperation:
                continue

    if "CNY" not in eur_rates or eur_rates["CNY"] <= 0:
        return {}

    eur_to_cny = eur_rates["CNY"]
    result: dict[str, FxRate] = {}

    if "EUR" in target_currencies:
        result["EUR"] = FxRate(
            currency="EUR",
            rate_to_cny=_quantize_rate(eur_to_cny),
            source_name="ECB_XML_CROSS",
            source_url=ECB_PAGE_URL,
            quote_unit="1",
            quote_direction="EUR/CNY",
            data_date=data_date,
            published_at=data_date,
            fetched_at_utc=now_iso,
            conversion_path=f"1 EUR = {eur_to_cny} CNY",
            raw_value=str(eur_to_cny),
            fallback_reason=fallback_reason,
        )

    for ccy in target_currencies:
        if ccy in ("CNY", "EUR"):
            continue
        if ccy in eur_rates and eur_rates[ccy] > 0:
            eur_to_target = eur_rates[ccy]
            cross_rate = eur_to_cny / eur_to_target
            result[ccy] = FxRate(
                currency=ccy,
                rate_to_cny=_quantize_rate(cross_rate),
                source_name="ECB_XML_CROSS",
                source_url=ECB_PAGE_URL,
                quote_unit="1",
                quote_direction=f"EUR/CNY ÷ EUR/{ccy}",
                data_date=data_date,
                published_at=data_date,
                fetched_at_utc=now_iso,
                conversion_path=f"{eur_to_cny} / {eur_to_target}",
                raw_value=f"EUR/CNY={eur_to_cny};EUR/{ccy}={eur_to_target}",
                fallback_reason=fallback_reason,
            )

    return result


def parse_boc_html(
    html_text: str,
    target_currencies: set[str],
    fetched_at_utc: str | None = None,
    fallback_reason: str = "",
) -> dict[str, FxRate]:
    """Parse Bank of China whpj HTML table (中行折算价, strictly per 100 units)."""
    now_iso = fetched_at_utc or _utc_now_iso()
    result: dict[str, FxRate] = {}
    rows = _BOC_TR_RE.findall(html_text)
    for row in rows:
        cells = [_HTML_TAG_RE.sub("", c).strip() for c in _BOC_TD_RE.findall(row)]
        if len(cells) < 7:
            continue
        ccy_name = cells[0]
        iso = BOC_NAME_TO_ISO.get(ccy_name)
        if not iso or iso not in target_currencies or iso in result:
            continue
        # Column 5 is 中行折算价 (index 5 in standard BOC table: 货币名称,现汇买入,现钞买入,现汇卖出,现钞卖出,中行折算价,发布时间)
        mid_str = cells[5]
        pub_time = cells[6]
        try:
            per_100 = Decimal(mid_str)
            if not per_100.is_finite() or per_100 <= 0:
                continue
        except Exception:
            continue
        rate = per_100 / Decimal("100")
        data_date = pub_time[:10].replace(".", "-") if len(pub_time) >= 10 else ""
        result[iso] = FxRate(
            currency=iso,
            rate_to_cny=_quantize_rate(rate),
            source_name="BOC_WHPJ",
            source_url=BOC_WHPJ_URL,
            quote_unit="100",
            quote_direction=f"100{iso}/CNY (中行折算价)",
            data_date=data_date,
            published_at=pub_time,
            fetched_at_utc=now_iso,
            conversion_path=f"{per_100} / 100",
            raw_value=mid_str,
            fallback_reason=fallback_reason,
        )
    return result


MAX_FX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MiB cap for official FX endpoints


def _http_get(url: str, timeout: int = 10) -> bytes:
    import ssl
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FlightMonitor/1.0",
            "Accept": "*/*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_FX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_FX_RESPONSE_BYTES:
                raise ValueError(f"FX response exceeded safety cap ({MAX_FX_RESPONSE_BYTES} bytes)")
            return raw
    except (urllib.error.URLError, ssl.SSLError) as exc:
        # On Windows, Python's bundled OpenSSL may fail AIA intermediate cert fetching
        # for endpoints like ecb.europa.eu; fall back to native curl (Schannel TLS verified).
        import shutil
        import subprocess

        curl_bin = shutil.which("curl.exe") or shutil.which("curl")
        is_tls_err = (
            isinstance(exc, ssl.SSLError)
            or isinstance(getattr(exc, "reason", None), ssl.SSLError)
            or "CERTIFICATE_VERIFY_FAILED" in str(exc)
        )
        if curl_bin and is_tls_err:
            proc = subprocess.run(
                [
                    curl_bin, "-sSfL",
                    "--max-time", str(timeout),
                    "--max-filesize", str(MAX_FX_RESPONSE_BYTES),
                    "-A", "FlightMonitor/1.0",
                    url,
                ],
                capture_output=True,
                timeout=timeout + 5,
            )
            if proc.returncode == 63:
                raise ValueError(f"FX response exceeded safety cap ({MAX_FX_RESPONSE_BYTES} bytes)")
            if proc.returncode == 0 and proc.stdout:
                if len(proc.stdout) > MAX_FX_RESPONSE_BYTES:
                    raise ValueError(f"FX response exceeded safety cap ({MAX_FX_RESPONSE_BYTES} bytes)")
                return proc.stdout
        raise


def fetch_live_fx(
    currencies: list[str],
    *,
    evidence_dir: Path | None = None,
) -> tuple[dict[str, FxRate], list[str]]:
    """Fetch unified per-run FX snapshot across CFETS -> ECB XML -> BOC fallback."""
    now_iso = _utc_now_iso()
    wanted = {c.strip().upper() for c in currencies if c and c.strip()}
    wanted.add("CNY")
    snapshot: dict[str, FxRate] = {"CNY": cny_identity_rate(now_iso)}
    errors: list[str] = []

    if evidence_dir is not None:
        evidence_dir.mkdir(parents=True, exist_ok=True)

    missing = wanted - set(snapshot.keys())

    # 1. CFETS
    if missing:
        try:
            raw = _http_get(CFETS_JSON_URL)
            if evidence_dir is not None:
                (evidence_dir / "cfets_ccpr.json").write_bytes(raw)
            parsed = parse_cfets_json(raw, missing, fetched_at_utc=now_iso)
            snapshot.update(parsed)
        except Exception as exc:
            errors.append(f"CFETS_FAILED:{exc}")

    # 2. ECB XML cross-rate
    missing = wanted - set(snapshot.keys())
    if missing:
        reason = "; ".join(errors) if errors else "CFETS_MISSING_CURRENCY"
        try:
            raw = _http_get(ECB_XML_URL)
            if evidence_dir is not None:
                (evidence_dir / "ecb_eurofxref_daily.xml").write_bytes(raw)
            parsed = parse_ecb_xml(raw, missing, fetched_at_utc=now_iso, fallback_reason=reason)
            snapshot.update(parsed)
        except Exception as exc:
            errors.append(f"ECB_FAILED:{exc}")

    # 3. BOC WHPJ
    missing = wanted - set(snapshot.keys())
    if missing:
        reason = "; ".join(errors) if errors else "CFETS_ECB_MISSING_CURRENCY"
        try:
            raw = _http_get(BOC_WHPJ_URL)
            if evidence_dir is not None:
                (evidence_dir / "boc_whpj.html").write_bytes(raw)
            try:
                html_text = raw.decode("utf-8")
            except UnicodeDecodeError:
                html_text = raw.decode("gb18030", errors="replace")
            else:
                if not any(k in html_text for k in ("美元", "欧元", "港币")):
                    alt_text = raw.decode("gb18030", errors="replace")
                    if any(k in alt_text for k in ("美元", "欧元", "港币")):
                        html_text = alt_text
            parsed = parse_boc_html(html_text, missing, fetched_at_utc=now_iso, fallback_reason=reason)
            snapshot.update(parsed)
        except Exception as exc:
            errors.append(f"BOC_FAILED:{exc}")

    still_missing = sorted(wanted - set(snapshot.keys()))
    for ccy in still_missing:
        errors.append(f"MISSING_FX:{ccy}")

    return snapshot, errors


def convert_to_cny(amount: Decimal | str | int | float, currency: str, snapshot: dict[str, FxRate]) -> Decimal | None:
    """Convert original-currency amount to exact Decimal CNY; return None if FX missing or invalid amount."""
    ccy = currency.strip().upper()
    if ccy not in snapshot:
        return None
    try:
        amt = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return None
    if not amt.is_finite():
        return None
    rate = snapshot[ccy].rate_decimal()
    if not rate.is_finite() or rate <= 0:
        return None
    return amt * rate


def format_cny(val: Decimal) -> str:
    return str(val.quantize(CNY_DISPLAY_QUANT, rounding=ROUND_HALF_UP))


def decompose_price_and_fx_change(
    prev_orig: Decimal | str,
    prev_rate: Decimal | str,
    cur_orig: Decimal | str,
    cur_rate: Decimal | str,
) -> dict[str, Decimal]:
    """Exact Section 08 decomposition:
    price_effect = (P_cur - P_prev) * R_prev
    fx_effect    = P_cur * (R_cur - R_prev)
    total_delta  = price_effect + fx_effect == P_cur*R_cur - P_prev*R_prev
    """
    with localcontext() as ctx:
        ctx.prec = 50
        p_prev = Decimal(str(prev_orig))
        r_prev = Decimal(str(prev_rate))
        p_cur = Decimal(str(cur_orig))
        r_cur = Decimal(str(cur_rate))
        if not (p_prev.is_finite() and r_prev.is_finite() and p_cur.is_finite() and r_cur.is_finite()):
            raise ValueError("Non-finite input to decompose_price_and_fx_change")

        price_effect = (p_cur - p_prev) * r_prev
        fx_effect = p_cur * (r_cur - r_prev)
        total_delta = (p_cur * r_cur) - (p_prev * r_prev)
    return {
        "price_effect_cny": price_effect,
        "fx_effect_cny": fx_effect,
        "total_delta_cny": total_delta,
    }
