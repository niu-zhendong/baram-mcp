"""Read one complete, bounded, single-region checkMesh log. Never run checkMesh."""
import os
from pathlib import Path
import re

from .progress import _FATAL
from .reader import NUM, case_dir, decode_log, folder, inspect, numeric, regular
from .restart import _same_path

_STATUS = {
    "missing": "未找到指定名称的网格检查日志。",
    "unreadable": "不能安全读取完整日志，或文件超出大小限制。",
    "multiple": "存在多个日志、检查段或时间步，未合并统计。",
    "history": "日志记录的算例路径与当前目录不符，数值仅供历史参考。",
    "stale": "网格文件或检查字典晚于日志，需重新核对。",
    "incomplete": "日志为空、尚未完整结束或读取期间有更新。",
    "failed": "日志明确报告检查失败或运行异常。",
    "unverified": "无法核对检查来源、网格范围或关键数值。",
    "finished": "日志完整结束并报告 Mesh OK，未独立验证网格。",
}
_LOGS = ("log.checkMesh", "checkMesh.log")
_MESH = ("points", "faces", "owner", "neighbour", "boundary")
_COUNTS = re.compile(r"(points|faces|internal faces|cells|boundary patches):\s*(\d{1,18})", re.ASCII)
_REGIONS = re.compile(r"Number of regions:\s*(\d{1,12})\b", re.ASCII)
_NON_ORTH = re.compile(rf"Mesh non-orthogonality Max:\s*({NUM})\s+average:\s*({NUM})", re.ASCII)
_MAX = re.compile(rf"Max (skewness|aspect ratio)\s*[=:]\s*({NUM})(?=\s|,|$)", re.ASCII)
_FAILED = re.compile(r"Failed\s+(\d{1,12})\s+mesh checks?\.?", re.ASCII)
_HEADER = re.compile(r"(Case|Exec|Build|nProcs)\s*:\s*(.*)|"
                     r"(Time|Create mesh for time)\s*=\s*(.*)")


def _parse(text, root, result):
    """Keep partial diagnostics, but never combine different runs or time steps."""
    metrics, headers = {}, {}
    partial = bool(text and not text.endswith("\n"))
    complete = text.rpartition("\n")[0]
    fatal = bool(_FATAL.search(text))
    result["fatal"] = fatal
    last, summary = "", None
    for raw in complete.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if len(line) > 8192:
            return "unverified"
        last = line
        header = _HEADER.fullmatch(line)
        if header:
            key, value = header[1] or header[3], header[2] if header[1] else header[4]
        elif line in ("Mesh stats", "End"):
            key, value = line, True
        elif line in ("Mesh OK.", "Mesh OK") or _FAILED.fullmatch(line):
            if summary is not None:
                return "multiple"
            summary = line
            continue
        else:
            if match := _COUNTS.fullmatch(line):
                fields = {match[1].replace(" ", "_"): int(match[2])}
            elif match := _REGIONS.match(line):
                fields = {"regions": int(match[1])}
            elif match := _NON_ORTH.fullmatch(line):
                fields = {"max_non_orthogonality_deg": match[1],
                          "mean_non_orthogonality_deg": match[2]}
            elif match := _MAX.match(line.lstrip("* ")):
                fields = {"max_" + match[1].replace(" ", "_"): match[2]}
            else:
                continue
            if summary is not None or fields.keys() & metrics.keys():
                return "multiple"
            for name, val in fields.items():
                if isinstance(val, int):
                    metrics[name] = val
                elif numeric(val):
                    metrics[name] = float(val)
                else:
                    fatal = result["fatal"] = True
            continue
        if key in headers or (summary is not None and key != "End"):
            return "multiple"
        headers[key] = value

    source = headers.get("Case")
    belongs = bool(source and _same_path(source, root))
    failed = _FAILED.fullmatch(summary or "")
    result.update(metrics=metrics, failed_checks=int(failed[1]) if failed else None,
                  belongs_to_case=belongs, mesh_ok_seen=bool(summary and not failed),
                  end_marker_seen="End" in headers)
    if source and not belongs:
        return "history"
    if fatal or failed:
        return "failed"
    if partial or last != "End":
        return "incomplete"
    command = headers.get("Exec", "")
    time = headers.get("Time")
    maximum = metrics.get("max_non_orthogonality_deg", -1)
    mean = metrics.get("mean_non_orthogonality_deg", -1)
    if (not belongs or not result["mesh_ok_seen"] or "Mesh stats" not in headers
            or not re.search(r'(?:^|[\\/])"?checkMesh(?:\.exe)?"?(?:\s|$)', command, re.I)
            or re.search(r"(?:^|\s)-(?:region|allRegions|parallel)\b", command)
            or headers.get("nProcs") != "1" or time not in ("constant", "0")
            or time != headers.get("Create mesh for time")
            or metrics.get("regions") != 1 or metrics.get("cells", 0) <= 0
            or not 0 <= mean <= maximum <= 180
            or metrics.get("max_skewness", -1) < 0):
        return "unverified"
    return "finished"


def _check(root, result):
    if not folder(root):
        return "unreadable"
    logs = [root / name for name in _LOGS if os.path.lexists(root / name)]
    if not logs:
        return "missing"
    if len(logs) > 1:
        return "multiple"
    log = logs[0]
    result["file"] = log.name
    before = inspect(log)
    limit = 2 << 20
    if before is None or not regular(log) or before.st_size > limit:
        return "unreadable"
    with log.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())) or not regular(log):
            return "unreadable"
        data = stream.read(limit + 1)
    after = inspect(log)
    if after is None or not regular(log) or not os.path.samestat(before, after):
        return "unreadable"
    if (before.st_size != len(data)
            or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
        return "incomplete"
    text = decode_log(data)
    if "\x00" in text:
        return "unreadable"
    state = _parse(text, root, result)
    if state != "finished":
        return state
    for parent in (root / "system", root / "0"):
        if os.path.lexists(parent) and not folder(parent):
            return "unverified"
    mesh = root / "constant/polyMesh"
    if (not folder(mesh) or os.path.lexists(root / "constant/regionProperties")
            or os.path.lexists(root / "0/polyMesh")):
        return "unverified"
    inputs = [mesh / name for name in _MESH]
    quality = root / "system/meshQualityDict"
    if os.path.lexists(quality):
        inputs.append(quality)
    for path in inputs:
        if not regular(path):
            return "unverified"
        stamp = path.lstat()
        if not stamp.st_size:
            return "unverified"
        if stamp.st_mtime_ns > before.st_mtime_ns:
            return "stale"
    return "finished"


def mesh_quality(case: Path) -> dict:
    """Return checkMesh diagnostics for an exported case or a .bf/case directory."""
    result = dict(file=None, metrics={}, failed_checks=None, fatal=False,
                  belongs_to_case=False, mesh_ok_seen=False, end_marker_seen=False)
    try:
        status = _check(case_dir(case), result)
    except (OSError, ValueError):
        status = "unreadable"
    result.update(status=status, status_text=_STATUS[status],
                  note="仅解析单区域串行 checkMesh 文本日志，核对常量网格文件的修改时间。"
                       "路径和时间相符仍不能证明网格相同，也不代表边界层、网格无关性或收敛通过。")
    return result
