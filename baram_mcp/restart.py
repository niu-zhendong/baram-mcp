"""Conservative evidence check for local, single-region, steady BARAM runs."""
from collections import defaultdict
import math
import os
from pathlib import Path
import re

from .reader import (RESIDUAL, case_dir, entries, folder, inspect, numeric, read,
                    records_in, regular, table_rows)


def _item(text, key):
    values = re.findall(r"(?m)^" + re.escape(key) + r"[ \t]*:[ \t]*([^\r\n]*)", text)
    return values[0].strip() if len(values) == 1 else ""


def _same_path(recorded, expected):
    # Never open or resolve paths supplied by log/config content.
    return (os.path.normcase(os.path.normpath(recorded.strip("'\""))) ==
            os.path.normcase(os.path.abspath(expected)))


def _field_ok(path, time):
    """Check identity and framing only. No parsing binary field values."""
    before = inspect(path)
    if not before or not regular(path):
        return False
    with path.open("rb") as stream:
        if not os.path.samestat(os.fstat(stream.fileno()), before) or not regular(path):
            return False
        header = stream.read(2048).split(b"internalField", 1)
        stream.seek(max(0, before.st_size - 256))
        footer = stream.read(256)
        after = os.fstat(stream.fileno())
    return bool(len(header) == 2 and before.st_size == after.st_size
                and before.st_mtime_ns == after.st_mtime_ns
                and re.search(rb'\bobject\s+' + path.name.encode("ascii") + rb'\s*;', header[0])
                and re.search(rb'\blocation\s+"' + str(time).encode("ascii") + rb'"\s*;', header[0])
                and re.search(rb"// \*{5,} //\s*\Z", footer))


def _snapshots(root, start, end, count, fields, result, issues):
    parts = [p for p in entries(root) if re.fullmatch(r"processor\d+", p.name) and folder(p)]
    result["processor_count"] = len(parts)
    if not 1 <= count <= 256 or len(parts) > 256:
        issues.append("日志缺少有效 nProcs 或分区数超过 256。")
        return
    if count == 1 and not parts:
        parts = [root]
    elif {p.name for p in parts} != {f"processor{i}" for i in range(count)}:
        issues.append("分区编号、数量与日志 nProcs 不一致。")
    saved = {}
    for part in parts:
        times = [float(p.name) for p in entries(part) if numeric(p.name) and folder(p)]
        saved[part.name] = max(times, default=None)
        if saved[part.name] != end:
            issues.append(f"{part.name} 的最新保存步与日志末步不一致。")
        for step in sorted({start, end} - {0, None}):
            directory = part / str(step)
            stamp = directory / "uniform/time"
            value = re.search(r"(?m)^value\s+(\d+)\s*;", read(stamp)) if regular(stamp) else None
            if not value or int(value[1]) != step:
                issues.append(f"{part.name}/{step} 的 uniform/time 缺失或不符。")
            bad = [name for name in fields if not _field_ok(directory / name, step)]
            if bad:
                issues.append(f"{part.name}/{step} 的场文件缺失、损坏或标识不符，涉及 {', '.join(bad)}。")
    result.update(saved_times=saved, fields_checked=fields)
    if saved and len(saved) == count and len(set(saved.values())) == 1:
        result["latest_time"] = next(iter(saved.values()))


def _residual_match(row, block):
    residuals = {r[1]: (float(r[2]), float(r[3])) for r in RESIDUAL.finditer(block)}
    if set(residuals) != {k.removesuffix("_initial") for k in row if k.endswith("_initial")}:
        return False
    for field, pair in residuals.items():
        for suffix, expected in zip(("_initial", "_final"), pair):
            value = row.get(field + suffix, "")
            if not numeric(value) or not math.isclose(float(value), expected, rel_tol=1e-5):
                return False
    return bool(residuals)


def _monitors(project, start, steps, blocks, expected_forces, result, issues):
    groups = defaultdict(dict)
    files = ("solverInfo.dat", "coefficient.dat", "coefficients.dat", "forceCoeffs.dat")
    for name, data in records_in(project, files):
        path = Path(name)
        key = ("solver" if path.name == files[0] else "force", path.parent.parent.name)
        segment = float(path.parent.name)
        if segment in groups[key]:
            issues.append(f"{key[1]} 同一步有多个数据源。")
        groups[key][segment] = data
    if not any(kind == "solver" for kind, _ in groups):
        issues.append("未找到 solverInfo。")
    force_names = {name for kind, name in groups if kind == "force"}
    if not force_names or not expected_forces <= force_names:
        issues.append("缺少气动力系数记录。")
    result["monitors"] = []
    for (kind, name), segments in groups.items():
        text = segments.get(start, "")
        previous = max((s for s in segments if s < start), default=None)
        prior_end = None
        if previous is not None:
            for row in table_rows(segments[previous]):
                prior_end = float(next(iter(row.values())))
            if not segments[previous].endswith("\n") or prior_end != start:
                issues.append(f"{name} 的上段记录未完整衔接续算起点。")
        elif start:
            issues.append(f"{name} 缺少续算起点之前的记录。")
        times = []
        for i, row in enumerate(table_rows(text)):
            times.append(float(next(iter(row.values()))))
            if kind == "solver" and (i >= len(blocks) or not _residual_match(row, blocks[i])):
                issues.append(f"{name} 第 {i + 1} 条残差与求解日志不一致。")
                break
            if kind == "force" and (not {"Cl", "Cd"} <= row.keys()
                                    or not all(numeric(v) for v in row.values())):
                issues.append(f"{name} 的力系数未识别或包含非有限值。")
                break
        row_count = sum(bool(s.strip()) and not s.lstrip().startswith("#") for s in text.splitlines())
        if max(segments) != start or not text.endswith("\n") or len(times) != row_count or times != steps:
            issues.append(f"{name} 续算段缺失、截断或与日志步序不一致。")
        result["monitors"].append(dict(name=name, kind=kind, previous_end=prior_end,
                                       rows=len(times), last_time=times[-1] if times else None))


def _audit(project, result, issues):
    root = case_dir(project)
    log = root / "stdout.log"
    before = inspect(log)
    data = read(log, 16 << 20)
    err = read(root / "stderr.log")
    if err.strip():
        issues.append("stderr.log 非空，请复核。")
    if re.search(r"FOAM FATAL|floating point exception\b(?! trapping)|\bnan\b|\binf\b|"
                 r"segmentation fault|MPI_ABORT|job aborted|error reported", data, re.I):
        issues.append("日志中有异常或非有限数值标记。")
    count = _item(data, "nProcs")
    count = int(count) if count.isdigit() else 0
    build = _item(data, "Build")
    if not build or not _item(data, "Date") or not _item(data, "Time"):
        issues.append("日志表头缺失或含多次运行。")
    if not _same_path(_item(data, "Case"), root):
        issues.append("日志中的 Case 与当前算例路径不符，可能为复制的历史日志。")
    if project.suffix.lower() == ".bf":
        cfg = read(project / "local.cfg")
        if not _same_path(_item(cfg, "case_full_path"), project) or _item(cfg, "np") != str(count):
            issues.append("local.cfg 工程路径或分区数与当前运行不一致。")
    starts = re.findall(r"(?m)^Create mesh for time\s*=\s*(\d+)[ \t\r]*$", data)
    start = int(starts[0]) if len(starts) == 1 else None
    steps = [int(s) for s in re.findall(r"(?m)^Time[ \t]*=[ \t]*(\d+)[ \t\r]*$", data)]
    end = steps[-1] if steps else None
    closed = bool(re.search(r"(?m)^End\s*" + (r"Finalising parallel run\s*" if count > 1 else "") +
                            r"\Z", data)) and data.endswith("\n")
    marker = re.search(r"(?m)^SIMPLE solution converged in (\d+) iterations", data)
    result.update(build=build[:120], date=_item(data, "Date")[:32], clock=_item(data, "Time")[:16],
                  n_procs=count, start_time=start, steps_tail=steps[-20:], new_steps=len(steps),
                  log_last_time=end, end_marker=closed, solver_reported_convergence=bool(marker))
    if not closed:
        issues.append("日志未完整结束，可能仍在计算或异常退出。")
    if marker and int(marker[1]) != end:
        issues.append("SIMPLE 声明的步数与日志末步不一致。")
    if start is None:
        issues.append("日志起始步缺失或不唯一。")
    if (start is None or not steps or any(t != start + n for n, t in enumerate(steps, 1))
            or len(steps) != len(re.findall(r"(?m)^Time[ \t]*=", data))):
        issues.append("仅支持步长为 1 的稳态计算，日志步序缺失或不连续。")
    fields = ["U", "p", "p_rgh", "T", "nut", "k", "omega"]
    _snapshots(root, start, end, count, fields, result, issues)
    if start is not None and end is not None:
        blocks = re.split(r"(?m)^Time[ \t]*=", data)[1:]
        monitors = set(re.findall(r"(?m)^forceCoeffs ([\w.+-]+):", data))
        _monitors(project, start, steps, blocks, monitors, result, issues)
    after = inspect(log)
    if (not before or not after or not os.path.samestat(before, after)
            or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size):
        issues.append("检查期间日志已变动，请稍后重试。")


def restart_audit(project: Path) -> dict:
    """Fail closed on incomplete, relocated, ambiguous or unsupported evidence."""
    result = {"latest_time": None, "note": "核对稳态续算链和场文件结构，未解析场数值。"
              "求解器的停止标志不能证明气动力收敛或网格无关性。"}
    issues = []
    try:
        _audit(project, result, issues)
    except (ValueError, OSError, OverflowError):
        issues.append("日志、配置或监测数据缺失、不可读、超限或格式不支持。")
    run_verified = not issues and result.get("start_time") is not None
    if result.get("start_time") == 0:
        issues.append("未检测到从非零时刻续算。")
    result.update(run_verified=run_verified, restart_verified=run_verified and not issues,
                  issues=issues[:32], issue_count=len(issues))
    return result
