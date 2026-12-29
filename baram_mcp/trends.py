"""Conservative forceCoeffs histories for steady, every-iteration monitoring."""
from collections import deque
import math
from pathlib import Path
import re

from .reader import SAFE, case_dir, entries, folder, numeric, read, regular


_NAMES = ("coefficient.dat", "forceCoeffs.dat", "coefficients.dat")
_KEYS = ("Time", "Cd", "Cl", "CmPitch")


def _parse(text, window, issues):
    """Keep the last unbroken suffix only. An uncertain segment cannot bridge runs."""
    ref, header = {}, []
    tail = deque(maxlen=window)
    first = None
    count = 0
    for raw in text.splitlines(keepends=True):
        if not raw.endswith(("\n", "\r")):
            issues.add("末行未写完，已忽略")
            break
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            fields = line.lstrip("# ").split()
            if fields and fields[0] == "Time":
                if header:
                    issues.add("文件内出现重复表头，跳过此文件")
                    return None
                if (not {"Cl", "Cd"} <= set(fields) or len(fields) != len(set(fields))
                        or len(fields) > 128 or any(not re.fullmatch(r"[A-Za-z0-9_().+-]{1,64}", k)
                                                   for k in fields)):
                    issues.add("表头缺少升阻力列、重复或过长")
                    return None
                header = fields
            elif ":" in line:
                if header:
                    issues.add("文件内参考条件重新声明，跳过此文件")
                    return None
                key, raw_value = line.lstrip("# ").split(":", 1)
                key = key.strip()
                literal = raw_value.strip()
                vector = literal.startswith("(") and literal.endswith(")")
                parts = (literal[1:-1] if vector else literal).split()
                if (not SAFE.fullmatch(key) or key in ref or len(ref) >= 32
                        or len(parts) != (3 if vector else 1) or not all(map(numeric, parts))):
                    issues.add("参考条件格式不明")
                    continue
                ref[key] = float(parts[0]) if len(parts) == 1 else list(map(float, parts))
            continue
        data = line.split()
        if not header or len(header) != len(data) or not all(map(numeric, data)):
            issues.add("存在缺列或无效数值，只保留其后的连续记录")
            tail.clear()
            count = 0
            continue
        row = {k: float(v) for k, v in zip(header, data) if k in _KEYS}
        t = row["Time"]
        if not t.is_integer() or abs(t) >= 2**53:
            issues.add("仅支持按整数迭代步输出的稳态记录")
            return None
        if tail and t != tail[-1]["Time"] + 1:
            issues.add("文件内步号重叠、回退或非逐步输出，只保留末段")
            tail.clear()
            count = 0
        if not tail:
            first = row
        tail.append(row)
        count += 1
    if not tail:
        issues.add("无可用的完整末段")
        return None
    vectors = ["dragDir", "liftDir", "CofR"] + (["pitchAxis"] if "CmPitch" in header else [])
    if (not all(isinstance(ref.get(k), list) and (k == "CofR" or any(ref[k])) for k in vectors)
            or not all(isinstance(ref.get(k), float) and ref[k] > 0 for k in ("magUInf", "lRef", "Aref"))):
        issues.add("缺少有效参考量或方向，禁止跨文件合并")
    return ref, header, first, tail, count


def _finite(x):
    return x if math.isfinite(x) else None


def _percent(changes, base):
    return {k: _finite(v / abs(base[k]) * 100) if base[k] and v is not None else None
            for k, v in changes.items()}


def _append(series, segment, filename, start, issues, window):
    ref, header, first, tail, count = segment
    if not start.is_integer() or first["Time"] != start + 1:
        issues.add("首步与所在重启目录不连续")
    if series:
        prior = series["tail"][-1]
        if prior["Time"] != start:
            issues.add("重启点与上一段重叠、回退或有缺口")
        if header != series["columns"] or ref != series["reference"]:
            issues.add("表头、参考轴或归一化参数发生变化")
    if series and not issues:
        diff = {k: _finite(first[k] - prior[k]) for k in first if k != "Time"}
        series["restarts"].append({"time": start, "next_time": first["Time"],
                                   "delta": diff, "delta_pct": _percent(diff, prior)})
    else:
        series = dict(monitor=filename.parent.parent.name, columns=header, reference=ref,
                      files=[], samples=0, tail=[], restarts=[])
    series["files"].append(filename.as_posix())
    series["samples"] += count
    series["tail"] = (series["tail"] + list(tail))[-window:]
    return series


def force_history(project: Path, window: int = 20, monitor: str | None = None) -> dict:
    """One result per comparable contiguous run, in monitor and restart order."""
    if type(window) is not int or not 2 <= window <= 200:
        raise ValueError("window 必须是 2 至 200 的整数")
    if monitor is not None and (not isinstance(monitor, str) or not SAFE.fullmatch(monitor)
                                or monitor.endswith(".")):
        raise ValueError("monitor 必须是监测对象名称")
    results, warnings = [], []
    seen = 0
    for obj in entries(case_dir(project) / "postProcessing"):
        if (monitor is not None and obj.name != monitor) or not folder(obj):
            continue
        active = None
        times = sorted((p for p in entries(obj) if numeric(p.name) and folder(p)),
                       key=lambda p: float(p.name))
        for directory in times[-8:]:
            files = [directory / n for n in _NAMES if regular(directory / n)]
            if not files and not active:
                continue
            seen += 1
            if seen > 24:
                raise ValueError("监测目录过多，请指定 monitor")
            if len(files) != 1:
                warnings.append(f"{obj.name}/{directory.name} 未找到唯一的系数文件，停止拼接")
                active = None
                continue
            path = files[0]
            rel = path.relative_to(project)
            issues = set()
            segment = _parse(read(path, 2**21), window, issues)
            contiguous = segment and not issues
            if segment:
                item = _append(active, segment, rel, float(directory.name), issues, window)
                if item is not active:
                    results.append(item)
                active = item
            if issues:
                warnings.append(f"{rel.as_posix()} " + "，".join(sorted(issues)))
            if not contiguous:
                active = None
    for item in results:
        rows = item["tail"]
        last = rows[-1]
        span = {}
        for key in last:
            if key != "Time":
                values = [r[key] for r in rows]
                span[key] = _finite(max(values) - min(values)) if len(values) > 1 else None
        item.update(last_complete_row=last, tail_samples=len(rows), tail_peak_to_peak=span,
                    tail_peak_to_peak_pct=_percent(span, last))
    return {"results": results, "found_coefficients": bool(results), "warnings": warnings,
            "window": window,
            "note": "按监测对象及重启顺序分段，每对象至多读取最近 8 个数值目录。"
                    "Time 为迭代步，系数无量纲。峰峰值百分比以窗口末值绝对值为基准，"
                    "续算增量为新首步减旧末步，百分比以旧末值绝对值为基准。"
                    "样本不足、分母为零或溢出时相应值为 null。表头一致无法证明工况相同或已收敛。"}
