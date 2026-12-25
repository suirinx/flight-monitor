"""Zero-dependency L3 evidence screenshot compression & retention helper.

Shared by `flight_cli.py compress-evidence` and `cdp_verifier.py --compress-evidence`.
Uses native `ffmpeg` (libwebp lossy + lossless fallback, or mjpeg) when available,
falling back cleanly to Windows PowerShell `.NET System.Drawing` JPEG encoding.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

EVIDENCE_IMAGE_EXTS: set[str] = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
EVIDENCE_OWNER_MARKER = ".flight_monitor_evidence"
_UNSAFE_PRUNE_MARKERS: frozenset[str] = frozenset(
    {".git", "pyproject.toml", "package.json", "config.yaml", "ledger.sqlite", "cargo.toml", "go.mod"}
)
_OWNED_RUN_DIR_RE = re.compile(
    r"^(?:(?:run|evidence|cdp|l3)_\d{2,14}(?:_\d{1,6})?|[A-Za-z0-9][A-Za-z0-9._-]*_(?:MANUAL_|MCP_)?\d{8}T\d{4,6}Z)$",
    re.I,
)
_OWNED_IMG_FILE_RE = re.compile(r"^(?:\d{2}_|evidence_|l3_|cdp_|manual_)", re.I)


def _iter_safe_evidence_images(
    target: Path,
    *,
    skip_dirs: set[Path],
    owner_prefix: str | None = None,
    require_owned_subdirs: bool = False,
) -> list[Path]:
    """Walk target without following symlinks/junctions and strictly excluding skipped/unowned/VCS dirs."""
    if _is_link_or_junction(target) or _dir_has_unsafe_markers(target):
        return []
    out: list[Path] = []
    target_res = target.resolve()
    for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        cur = Path(dirpath)
        is_root = cur.resolve() == target_res
        kept_dirs: list[str] = []
        for dn in sorted(dirnames):
            if dn.startswith("."):
                continue
            dp = cur / dn
            if _is_link_or_junction(dp) or dp in skip_dirs or _dir_has_unsafe_markers(dp):
                continue
            if is_root and require_owned_subdirs:
                ok_d, _ = _check_owned_evidence_dir(dp, owner_prefix=owner_prefix)
                if not ok_d:
                    continue
            kept_dirs.append(dn)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            fp = cur / fn
            if _is_link_or_junction(fp) or fp.suffix.lower() not in EVIDENCE_IMAGE_EXTS:
                continue
            if is_root and owner_prefix and not fn.startswith(owner_prefix):
                continue
            if fp.is_file():
                out.append(fp)
    return out


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or bool(hasattr(path, "is_junction") and path.is_junction())


def _dir_has_unsafe_markers(path: Path) -> bool:
    try:
        for child in path.iterdir():
            if child.name.lower() in _UNSAFE_PRUNE_MARKERS:
                return True
    except OSError:
        return True
    return False


def _check_owned_evidence_dir(path: Path, owner_prefix: str | None = None) -> tuple[bool, str]:
    if _is_link_or_junction(path):
        return False, "SYMLINK_OR_JUNCTION"
    if _dir_has_unsafe_markers(path):
        return False, "CONTAINS_PROJECT_OR_VCS_MARKER"
    prefix = str(owner_prefix or "").strip()
    if prefix and not path.name.startswith(prefix):
        return False, "OWNER_PREFIX_MISMATCH"
    if (path / EVIDENCE_OWNER_MARKER).is_file() or _OWNED_RUN_DIR_RE.fullmatch(path.name):
        return True, ""
    return False, "UNOWNED_DIRECTORY"


def write_evidence_marker(path: Path) -> None:
    """Create the Flight Monitor evidence ownership marker inside an evidence directory."""
    try:
        marker = path / EVIDENCE_OWNER_MARKER
        if not marker.exists():
            marker.write_text("flight-monitor-evidence\n", encoding="utf-8")
    except OSError:
        pass


def dir_size_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def resolve_compressed_evidence_path(raw_path: str | Path) -> str:
    """Resolve an evidence image path after in-place WebP/JPEG compression."""
    s = str(raw_path or "").strip()
    if not s:
        return ""
    p = Path(s)
    if p.is_file() and p.stat().st_size > 0:
        return str(p)
    for ext in (".webp", ".jpg", ".jpeg", ".png"):
        alt = p.with_suffix(ext)
        if alt.is_file() and alt.stat().st_size > 0:
            return str(alt)
    return s


def _compress_image_ffmpeg(
    ffmpeg_bin: str,
    src: Path,
    tmp_out: Path,
    *,
    fmt: str,
    max_width: int,
    quality: int,
    orig_size: int,
) -> tuple[bool, str]:
    """Compress image with native ffmpeg; for WebP tries lossless fallback on small/flat PNGs."""

    def _run_ff(cmd: list[str]) -> tuple[int, str]:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            return proc.returncode, (proc.stderr or "").strip()
        except Exception as exc:
            return 1, str(exc)

    if fmt == "webp":
        vf = f"scale='min({max_width},iw)':'min(16383,ih)':force_original_aspect_ratio=decrease"
        rc, err = _run_ff(
            [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src),
                "-frames:v", "1",
                "-vf", vf,
                "-c:v", "libwebp",
                "-q:v", str(quality),
                "-compression_level", "4",
                str(tmp_out),
            ]
        )
        lossy_size = tmp_out.stat().st_size if (rc == 0 and tmp_out.is_file()) else 0
        if rc != 0 and "unknown encoder" in err.lower():
            return False, f"MISSING_LIBWEBP:{err}"
        if lossy_size == 0 or lossy_size >= orig_size or orig_size <= 32768:
            tmp_ll = tmp_out.with_name(f".{src.stem}.fm_tmp_ll_{os.getpid()}.webp")
            try:
                rc_ll, err_ll = _run_ff(
                    [
                        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(src),
                        "-frames:v", "1",
                        "-vf", vf,
                        "-c:v", "libwebp",
                        "-lossless", "1",
                        "-compression_level", "6",
                        str(tmp_ll),
                    ]
                )
                ll_size = tmp_ll.stat().st_size if (rc_ll == 0 and tmp_ll.is_file()) else 0
                if ll_size > 0 and (lossy_size == 0 or ll_size < lossy_size):
                    os.replace(tmp_ll, tmp_out)
                    return True, ""
                if lossy_size > 0:
                    return True, ""
                return False, err_ll or err
            finally:
                if tmp_ll.exists():
                    try:
                        tmp_ll.unlink()
                    except OSError:
                        pass
        return lossy_size > 0, err

    qscale = max(2, min(31, round(31 - (quality / 100.0) * 29)))
    vf = f"scale='min({max_width},iw)':'min(65500,ih)':force_original_aspect_ratio=decrease,format=yuvj420p"
    rc, err = _run_ff(
        [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-frames:v", "1",
            "-vf", vf,
            "-qscale:v", str(qscale),
            str(tmp_out),
        ]
    )
    ok = rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0
    return ok, err


def _compress_image_powershell(
    ps_bin: str,
    src: Path,
    tmp_out: Path,
    *,
    max_width: int,
    quality: int,
) -> tuple[bool, str]:
    """Fallback zero-dependency JPEG compression via Windows .NET System.Drawing."""
    ps_script = (
        "Add-Type -AssemblyName System.Drawing; "
        "$img = [System.Drawing.Image]::FromFile($env:FM_SRC); "
        "try { "
        "$w = $img.Width; $h = $img.Height; $maxW = [int]$env:FM_MAXW; "
        "if ($w -gt $maxW) { $nh = [Math]::Max(1, [int][Math]::Round($h * ($maxW / [double]$w))); $nw = $maxW } "
        "else { $nw = $w; $nh = $h }; "
        "$bmp = New-Object System.Drawing.Bitmap($nw, $nh); "
        "try { "
        "$g = [System.Drawing.Graphics]::FromImage($bmp); "
        "try { "
        "$g.Clear([System.Drawing.Color]::White); "
        "$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
        "$g.DrawImage($img, 0, 0, $nw, $nh) "
        "} finally { $g.Dispose() }; "
        "$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | "
        "Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1; "
        "$ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
        "$ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]$env:FM_QUAL); "
        "$bmp.Save($env:FM_DST, $codec, $ep) "
        "} finally { $bmp.Dispose() } "
        "} finally { $img.Dispose() }"
    )
    env = dict(
        os.environ,
        FM_SRC=str(src),
        FM_DST=str(tmp_out),
        FM_MAXW=str(max_width),
        FM_QUAL=str(quality),
    )
    try:
        proc = subprocess.run(
            [ps_bin, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:
        return False, str(exc)
    ok = proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0
    return ok, (proc.stderr or "").strip()


def compress_evidence_dir(
    target_path: Path | str,
    *,
    max_width: int = 1440,
    quality: int = 78,
    fmt: str = "webp",
    in_place: bool = False,
    keep_latest: int | None = None,
    owner_prefix: str | None = None,
) -> dict[str, Any]:
    """Compress evidence screenshots (file or recursive directory) and optionally prune old owned runs."""
    target = Path(target_path)
    if not target.exists():
        raise FileNotFoundError(f"Evidence target not found: {target}")

    eff_max_width = max(16, int(max_width))
    eff_quality = max(1, min(100, int(quality)))
    req_fmt = str(fmt or "webp").strip().lower()
    eff_in_place = bool(in_place)
    eff_owner_prefix = str(owner_prefix or "").strip() or None
    if keep_latest is not None:
        keep_latest = int(keep_latest)
        if keep_latest < 1:
            raise ValueError("--keep-latest must be >= 1")

    pruned: list[dict[str, Any]] = []
    skipped_unowned_dirs: list[dict[str, str]] = []
    skip_dir_paths: set[Path] = set()
    target_blocked = False
    pruned_bytes = 0
    if target.is_dir() and keep_latest is not None:
        if _is_link_or_junction(target):
            target_blocked = True
            skipped_unowned_dirs.append({"path": str(target), "reason": "TARGET_SYMLINK_OR_JUNCTION"})
        elif _dir_has_unsafe_markers(target):
            target_blocked = True
            skipped_unowned_dirs.append({"path": str(target), "reason": "TARGET_CONTAINS_PROJECT_OR_VCS_MARKER"})
        else:
            children = [p for p in target.iterdir() if not p.name.startswith(".")]
            owned_dirs: list[Path] = []
            for p in children:
                if p.is_dir() or _is_link_or_junction(p):
                    if not p.is_dir() and not _is_link_or_junction(p):
                        continue
                    ok_dir, skip_reason = _check_owned_evidence_dir(p, owner_prefix=eff_owner_prefix)
                    if ok_dir:
                        owned_dirs.append(p)
                    else:
                        skip_dir_paths.add(p)
                        skipped_unowned_dirs.append({"path": str(p), "reason": skip_reason})

            child_dirs = sorted(
                owned_dirs,
                key=lambda p: (p.stat().st_mtime_ns, p.name),
                reverse=True,
            )
            for old_d in child_dirs[keep_latest:]:
                if _is_link_or_junction(old_d):
                    skipped_unowned_dirs.append({"path": str(old_d), "reason": "SYMLINK_OR_JUNCTION"})
                    continue
                sz = dir_size_bytes(old_d)
                shutil.rmtree(old_d)
                pruned_bytes += sz
                pruned.append({"path": str(old_d), "type": "dir", "reclaimed_bytes": sz})

            target_marked = (
                (target / EVIDENCE_OWNER_MARKER).is_file()
                or bool(_OWNED_RUN_DIR_RE.fullmatch(target.name))
                or target.name.lower() in ("evidence", "ev_runs")
            )
            child_imgs = sorted(
                [
                    p for p in children
                    if p.is_file()
                    and not _is_link_or_junction(p)
                    and p.suffix.lower() in EVIDENCE_IMAGE_EXTS
                    and (not eff_owner_prefix or p.name.startswith(eff_owner_prefix))
                    and (target_marked or bool(eff_owner_prefix) or bool(_OWNED_IMG_FILE_RE.match(p.name)))
                ],
                key=lambda p: (p.stat().st_mtime_ns, p.name),
                reverse=True,
            )
            for old_f in child_imgs[keep_latest:]:
                sz = old_f.stat().st_size
                old_f.unlink()
                pruned_bytes += sz
                pruned.append({"path": str(old_f), "type": "file", "reclaimed_bytes": sz})

    ffmpeg_bin = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    ps_bin = (shutil.which("powershell.exe") or shutil.which("powershell")) if os.name == "nt" else None
    if ffmpeg_bin:
        backend = "ffmpeg"
        actual_fmt = req_fmt
    elif ps_bin:
        backend = "powershell_system_drawing"
        actual_fmt = "jpg"
    else:
        return {
            "target": str(target),
            "backend": "none",
            "requested_format": req_fmt,
            "actual_format": req_fmt,
            "in_place": eff_in_place,
            "status": "SKIPPED_NO_ENCODER",
            "files_scanned": 0,
            "files_compressed": 0,
            "files_skipped": 0,
            "files_failed": 0,
            "original_bytes": 0,
            "compressed_bytes": 0,
            "saved_bytes": 0,
            "saved_pct": 0.0,
            "pruned_count": len(pruned),
            "pruned_bytes": pruned_bytes,
            "pruned": pruned,
            "skipped_unowned_count": len(skipped_unowned_dirs),
            "skipped_unowned_dirs": skipped_unowned_dirs,
            "items": [],
        }

    if target.is_file():
        candidates = [] if _is_link_or_junction(target) else [target]
    elif target_blocked:
        candidates = []
    else:
        candidates = _iter_safe_evidence_images(
            target,
            skip_dirs=skip_dir_paths,
            owner_prefix=eff_owner_prefix,
            require_owned_subdirs=(keep_latest is not None or eff_owner_prefix is not None),
        )

    items: list[dict[str, Any]] = []
    files_compressed = 0
    files_skipped = 0
    files_failed = 0
    total_orig = 0
    total_comp = 0

    for src in candidates:
        if not src.is_file():
            continue
        ext_l = src.suffix.lower()
        if ext_l not in EVIDENCE_IMAGE_EXTS:
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_UNSUPPORTED_EXT"})
            continue

        same_fmt_exts = {".webp"} if actual_fmt == "webp" else {".jpg", ".jpeg"}
        if ext_l in same_fmt_exts and (target.is_dir() or not eff_in_place):
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
            continue

        src_stat = src.stat()
        orig_size = src_stat.st_size
        if orig_size <= 0:
            files_skipped += 1
            items.append({"source": str(src), "status": "SKIPPED_EMPTY_SOURCE", "original_bytes": 0})
            continue

        out_ext = ".webp" if actual_fmt == "webp" else ".jpg"
        tmp_out = src.with_name(f".{src.stem}.fm_tmp_{os.getpid()}{out_ext}")
        try:
            if backend == "ffmpeg" and ffmpeg_bin:
                ok, err = _compress_image_ffmpeg(
                    ffmpeg_bin,
                    src,
                    tmp_out,
                    fmt=actual_fmt,
                    max_width=eff_max_width,
                    quality=eff_quality,
                    orig_size=orig_size,
                )
                if not ok and err.startswith("MISSING_LIBWEBP:") and ps_bin:
                    if tmp_out.exists():
                        tmp_out.unlink()
                    backend = "powershell_system_drawing"
                    actual_fmt = "jpg"
                    out_ext = ".jpg"
                    same_fmt_exts = {".jpg", ".jpeg"}
                    if ext_l in same_fmt_exts and (target.is_dir() or not eff_in_place):
                        files_skipped += 1
                        items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
                        continue
                    tmp_out = src.with_name(f".{src.stem}.fm_tmp_{os.getpid()}.jpg")
                    ok, err = _compress_image_powershell(
                        ps_bin,
                        src,
                        tmp_out,
                        max_width=eff_max_width,
                        quality=eff_quality,
                    )
            elif ps_bin:
                ok, err = _compress_image_powershell(
                    ps_bin,
                    src,
                    tmp_out,
                    max_width=eff_max_width,
                    quality=eff_quality,
                )
            else:
                ok, err = False, "NO_ENCODER"

            if not ok or not tmp_out.is_file():
                files_failed += 1
                items.append(
                    {
                        "source": str(src),
                        "status": "SKIPPED_ENCODE_ERROR",
                        "original_bytes": orig_size,
                        "error": err[:300],
                    }
                )
                continue

            new_size = tmp_out.stat().st_size
            if new_size <= 0 or new_size >= orig_size:
                files_skipped += 1
                items.append(
                    {
                        "source": str(src),
                        "status": "SKIPPED_NOT_SMALLER",
                        "original_bytes": orig_size,
                        "candidate_bytes": new_size,
                        "saved_bytes": 0,
                    }
                )
                continue

            dst = src if (ext_l in same_fmt_exts and eff_in_place) else src.with_suffix(out_ext)
            if not eff_in_place and dst.resolve() == src.resolve():
                files_skipped += 1
                items.append({"source": str(src), "status": "SKIPPED_ALREADY_TARGET_FORMAT"})
                continue
            os.replace(tmp_out, dst)
            try:
                os.utime(dst, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
            except OSError:
                pass

            deleted_original = False
            if eff_in_place and dst.resolve() != src.resolve():
                if dst.is_file() and dst.stat().st_size > 0 and dst.stat().st_size < orig_size:
                    src.unlink()
                    deleted_original = True

            saved = orig_size - new_size
            files_compressed += 1
            total_orig += orig_size
            total_comp += new_size
            items.append(
                {
                    "source": str(src),
                    "output": str(dst),
                    "status": "COMPRESSED",
                    "original_bytes": orig_size,
                    "compressed_bytes": new_size,
                    "saved_bytes": saved,
                    "deleted_original": deleted_original,
                }
            )
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

    total_saved = total_orig - total_comp
    saved_pct = round((total_saved / total_orig) * 100.0, 2) if total_orig > 0 else 0.0
    return {
        "target": str(target),
        "backend": backend,
        "requested_format": req_fmt,
        "actual_format": actual_fmt,
        "in_place": eff_in_place,
        "status": "PARTIAL" if files_failed > 0 else "OK",
        "files_scanned": len(candidates),
        "files_compressed": files_compressed,
        "files_skipped": files_skipped,
        "files_failed": files_failed,
        "original_bytes": total_orig,
        "compressed_bytes": total_comp,
        "saved_bytes": total_saved,
        "saved_pct": saved_pct,
        "pruned_count": len(pruned),
        "pruned_bytes": pruned_bytes,
        "pruned": pruned,
        "skipped_unowned_count": len(skipped_unowned_dirs),
        "skipped_unowned_dirs": skipped_unowned_dirs,
        "items": items,
    }
