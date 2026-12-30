"""Bounded local BARAM/OpenFOAM case reader."""
import math
import os
from pathlib import Path
import re
import stat

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
SAFE = re.compile(r"[A-Za-z0-9_+.-]{1,120}")
RESIDUAL = re.compile(r"Solving for\s+([\w.]+),\s*Initial residual\s*=\s*(" +
                      NUM + r"),\s*Final residual\s*=\s*(" + NUM + r"),\s*No Iterations\s+(\d+)")
TOOLS = {
    "case_status": "检查指定工程的文件、求解器配置、网格和时间目录。目录存在不证明计算完成。",
    "mesh_patches": "列出单区域 ASCII 网格 patch 名、几何类型和面数。非场变量边界条件。",
    "solver_residuals": "读取日志和 solverInfo 的方程残差、局部标志，不判断整体收敛。",
    "force_coeffs": "按文件表头读取最近的气动力系数，保留原列名，不混合算例或重启段。",
}


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def inspect(path):
    """Reject symlinks and Windows reparse points in any path component."""
    try:
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if is_link(info):
                return None
        return info
    except OSError:
        return None


def regular(path):
    s = inspect(path)
    return bool(s and stat.S_ISREG(s.st_mode) and s.st_nlink == 1)


def folder(path):
    s = inspect(path)
    return bool(s and stat.S_ISDIR(s.st_mode))


def entries(path):
    if not folder(path):
        return []
    out = []
    with os.scandir(path) as scan:
        for i, item in enumerate(scan):
            if i >= 10000:
                raise ValueError("目录项目过多")
            if SAFE.fullmatch(item.name) and not item.name.endswith("."):
                out.append(path / item.name)
    return sorted(out)


def read(path, limit=2**20, tail=False):
    before = inspect(path)
    if not before or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("文件不可读")
    with path.open("rb") as f:
        if not os.path.samestat(os.fstat(f.fileno()), before) or not regular(path):
            raise ValueError("文件已变动")
        if before.st_size > limit and tail:
            f.seek(before.st_size - limit)
            f.readline(limit)
        raw = f.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("文件过大")
        return raw.decode("utf-8-sig", errors="replace")


def decode_log(data: bytes) -> str:
    """Decode console output only. Keep dictionaries and MCP messages UTF-8."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if os.name == "nt":
            return data.decode("mbcs", errors="replace")
        return data.decode("utf-8-sig", errors="replace")


def numeric(name):
    return re.fullmatch(NUM, name) and math.isfinite(float(name))


def case_dir(project):
    if project.suffix.lower() == ".bf" and folder(project / "case"):
        return project / "case"
    return project


def status(project):
    root = case_dir(project)
    control = root / "system/controlDict"
    mesh = root / "constant/polyMesh"
    missing = [n for n in ("boundary", "points", "owner", "neighbour", "faces")
               if not regular(mesh / n)]
    solver = re.search(r"(?m)^\s*application\s+([\w.-]+)\s*;",
                       read(control) if regular(control) else "")
    children = entries(root)
    times = sorted((p.name for p in children if numeric(p.name) and folder(p)), key=float)
    parts = [p for p in children if re.fullmatch(r"processor\d+", p.name) and folder(p)]
    part = root / "processor0"
    part_times = sorted((p.name for p in entries(part) if numeric(p.name) and folder(p)), key=float)
    return {"case": project.name, "case_directory": root.relative_to(project).as_posix(),
            "configuration_files": [n for n in
            ("configuration", "configuration.h5", "local.cfg") if regular(project / n)],
            "application": solver[1] if solver else None,
            "missing_mesh_files": missing, "time_directories_tail": times[-12:],
            "initial_field_files": [p.name for p in entries(root / "0") if regular(p)][:64],
            "processor_directories": len(parts), "processor0_time_tail": part_times[-12:],
            "processor0_initial_fields": [p.name for p in entries(part / "0") if regular(p)][:64],
            "note": "仅报告实际文件，不推断求解完成、收敛或结果有效性。"}


def patches(root):
    p = case_dir(root) / "constant/polyMesh/boundary"
    if not regular(p):
        return {"patches": [], "note": "未找到可读的单区域 boundary。"}
    data = re.sub(r"/\*.*?\*/|//[^\n]*", "", read(p, 2**21), flags=re.S)
    count = re.search(r"(?m)^\s*(\d+)\s*\(", data)
    if not count or re.search(r"\bformat\s+binary\s*;", data):
        raise ValueError("不支持该边界格式")
    found = []
    for m in re.finditer(r'(?m)^\s*"?([\w.+:-]{1,120})"?\s*\{([^{}]*)\}', data[count.end():]):
        typ = re.search(r"\btype\s+([\w.-]+)\s*;", m[2])
        faces = re.search(r"\bnFaces\s+(\d+)\s*;", m[2])
        if typ and faces:
            found.append({"name": m[1], "type": typ[1], "nFaces": int(faces[1])})
    if len(found) != int(count[1]) or len(found) > 512:
        raise ValueError("边界数量异常或格式不支持")
    return {"patches": found}


def records_in(project, names):
    seen = 0
    for obj in entries(case_dir(project) / "postProcessing"):
        if not folder(obj):
            continue
        times = sorted((p for p in entries(obj) if numeric(p.name) and folder(p)),
                       key=lambda p: float(p.name), reverse=True)
        for t in times[:8]:
            for name in names:
                p = t / name
                if not regular(p):
                    continue
                seen += 1
                if seen > 24:
                    raise ValueError("监测文件数量超出限制")
                yield p.relative_to(project).as_posix(), read(p, 2**21)


def table_rows(text):
    keys = []
    for line in text.splitlines(keepends=True):
        if not line.endswith(("\n", "\r")):
            continue  # Guard against partially flushed solver output.
        if line.lstrip().startswith("#"):
            fields = line.lstrip(" \t#").split()
            if fields and fields[0].lower() == "time":
                keys = fields if len(fields) <= 128 and len(set(fields)) == len(fields) else []
            continue
        values = line.split()
        if keys and len(values) == len(keys) and numeric(values[0]):
            yield dict(zip(keys, values))


def residuals(project):
    root = case_dir(project)
    logs = [p for directory in {project, root} for p in entries(directory) if (p.name.startswith("log.") or
            p.name.endswith(".log") or p.name == "log") and regular(p)]
    records = []
    for p in sorted(logs, key=lambda p: p.lstat().st_mtime_ns, reverse=True)[:6]:
        data = read(p, tail=True)
        t, last = None, {}
        for line in data.splitlines():
            step = re.fullmatch(r"\s*Time\s*=\s*(" + NUM + r")\s*", line)
            if step:
                t = step[1]
            m = RESIDUAL.search(line)
            if m and numeric(m[2]) and numeric(m[3]) and len(m[4]) <= 12:
                last[m[1]] = {"time": t, "initial": float(m[2]), "final": float(m[3]),
                              "iterations": int(m[4])}
        records.append({"file": p.relative_to(project).as_posix(), "last_by_field": dict(list(last.items())[-40:]),
                        "end_marker_seen": bool(re.search(r"(?m)^End\s*$", data)),
                        "fatal_marker_seen": "FOAM FATAL" in data})
    info, unsupported = [], []
    for filename, text in records_in(project, ("solverInfo.dat",)):
        row = None
        for row in table_rows(text):
            pass
        if not row:
            unsupported.append(filename)
            continue
        fields = [k[:-8] for k in row if k.endswith("_initial")]
        values = {}
        for var in fields:
            initial, final, iters = (row.get(var + s, "") for s in ("_initial", "_final", "_iters"))
            if numeric(initial) and numeric(final) and iters.isdigit():
                values[var] = {"initial": float(initial), "final": float(final), "iterations": int(iters)}
        flags = {k: v.lower() == "true" for k, v in row.items()
                 if k.endswith("_converged") and v.lower() in ("true", "false")}
        if values:
            info.append({"file": filename, "time": next(iter(row.values())), "last_by_field": values,
                         "equation_flags": flags})
        else:
            unsupported.append(filename)
    return {"logs": records, "solver_info": info, "empty_or_unrecognized": unsupported,
            "found_residuals": bool(info) or any(r["last_by_field"] for r in records),
            "note": "End 和方程标志均不代表气动力已收敛。不同文件可能存在写入时差。"}


def coefficients(project):
    results, unsupported = [], []
    for rel, text in records_in(project, ("coefficient.dat", "forceCoeffs.dat", "coefficients.dat")):
        tail = []
        for row in table_rows(text):
            if not ({"cl", "cd"} <= {k.lower() for k in row} and all(numeric(v) for v in row.values())):
                tail.clear()
                continue
            current = {k: float(v) for k, v in row.items()}
            if tail and (current.keys() != tail[-1].keys()
                         or next(iter(current.values())) <= next(iter(tail[-1].values()))):
                tail.clear()
            tail.append(current)
            tail = tail[-20:]
        if tail:
            span = {k: max(r[k] for r in tail) - min(r[k] for r in tail)
                    for k in tail[-1] if k.lower() in ("cl", "cd", "cmpitch")}
            results.append({"file": rel, "last_complete_row": tail[-1],
                            "tail_samples": len(tail), "tail_peak_to_peak": span})
        else:
            unsupported.append(rel)
    return {"results": results, "empty_or_unrecognized": unsupported,
            "found_coefficients": bool(results), "note": "末行和最近至多20行极差仅供观察，不判定收敛。"}
