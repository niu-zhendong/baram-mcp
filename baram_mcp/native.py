"""Optional Windows adapter. Only the fixed BARAM 26.3 worker can be invoked."""
from pathlib import Path
from contextlib import nullcontext
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from .reader import SAFE, case_dir, entries, folder, inspect, is_link, numeric, regular

HERE = Path(__file__).resolve().parent


class Refused(ValueError):
    """Fixed diagnostic messages safe for a client."""


def require(ok, why):
    if not ok:
        raise Refused(why)


def worker(mode, project, **kwargs):
    require(os.name == 'nt' and mode in ('config', 'fields'), '仅支持本机 Windows 上的配置和内部场读取。')
    host = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'USERPROFILE', 'LOCALAPPDATA',
        'APPDATA', 'TEMP', 'TMP', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMDATA',
        'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS', 'PATHEXT'}}
    env['PATH'] = str(host.parent) + os.pathsep + str(host.parent.parent)
    env['BARAM_MCP_JOB'] = json.dumps(dict(mode=mode, project=str(project), **kwargs))
    try:
        result = subprocess.run([str(host), '-NoLogo', '-NoProfile', '-NonInteractive',
                                 '-File', str(HERE / 'native_host.ps1')], env=env, cwd=HERE,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    except subprocess.TimeoutExpired:
        raise Refused('BARAM 组件读取超时。') from None
    lines = [line[11:] for line in result.stdout.splitlines() if line.startswith(b'BARAM_DATA ')]
    require(not result.returncode and len(lines) == 1 and len(lines[0]) < 262144,
            '原生组件运行失败。请确认安装路径、26.3.0 版本、PowerShell 脚本权限与工程格式。')
    return json.loads(lines[0])


def scan(root, skip_proc=False):
    """A bounded inventory. Reject links instead of silently dropping linked files."""
    require(folder(root), '目录或其父目录不可用。')
    files, pending, total, seen = {}, [root], 0, 0
    while pending:
        here = pending.pop()
        with os.scandir(here) as it:
            for item in it:
                p = here / item.name
                # Windows DirEntry.stat() can report zero links even for normal files.
                info = p.lstat()
                seen += 1
                require(seen <= 30000 and len(p.relative_to(root).parts) <= 20,
                        '目录过深或项目过多。')
                require(not is_link(info) and SAFE.fullmatch(item.name)
                        and not item.name.endswith('.') and not p.is_reserved(),
                        '含链接、保留名或不支持的文件名。')
                if stat.S_ISDIR(info.st_mode):
                    if not (skip_proc and p == root/'case'/'.foamProcInfo'):
                        pending.append(p)
                    continue
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, '仅支持非链接的常规文件。')
                total += info.st_size
                require(total <= 2 * 1024**3, '本版原生适配限 2 GiB 以内的小型工程。')
                files[p.relative_to(root).as_posix()] = (info.st_size, info.st_mtime_ns)
    return files


def copy_digest(src, dst=None):
    """Read from a verified descriptor. Destination files must not exist."""
    old = inspect(src)
    require(old and stat.S_ISREG(old.st_mode) and old.st_nlink == 1, '文件不可读或为链接。')
    checksum = hashlib.sha256()
    with src.open('rb') as reader:
        require(os.path.samestat(old, os.fstat(reader.fileno())), '读取前文件已被替换。')
        if dst:
            dst.parent.mkdir(parents=True, exist_ok=True)
            require(folder(dst.parent), '目标目录不可写或为链接。')
        with (dst.open('xb') if dst else nullcontext()) as out:
            while chunk := reader.read(1024**2):
                checksum.update(chunk)
                if out:
                    out.write(chunk)
        now = os.fstat(reader.fileno())
        require((old.st_size, old.st_mtime_ns) == (now.st_size, now.st_mtime_ns),
                '文件正在变化，请待保存或计算结束后重试。')
    return checksum.hexdigest()


def native_project(project):
    """Never call FileDB on the live project. Loading can refresh its scratch file."""
    src = project / 'configuration.h5'
    require(project.suffix.lower() == '.bf' and regular(src) and src.stat().st_size <= 64 << 20,
            '需要带有 configuration.h5 的本机 .bf 工程。')
    with tempfile.TemporaryDirectory(prefix='BaramMeta', suffix='.bf') as temp:
        copy = Path(temp)
        (copy / 'case').mkdir()
        digest = copy_digest(src, copy/'configuration.h5')
        result = worker('config', copy)
    require(copy_digest(src) == digest, '读取期间原生工程配置发生变化。')
    scratch = project / 'configuration'
    result['scratch_matches_saved'] = (copy_digest(scratch) == digest if regular(scratch) else None)
    result['h5_sha256'] = digest
    return result


def field_summary(project, step=None):
    root = case_dir(project)
    before = scan(root)
    require(regular(root/'case.foam'), '缺少 case.foam。')
    parts = [p for p in entries(root) if re.fullmatch(r'processor\d+', p.name) and folder(p)]
    require(1 <= len(parts) <= 256 and {p.name for p in parts} ==
            {f'processor{i}' for i in range(len(parts))}, '需要连续编号的本机分区。')
    saved = []
    for part in parts:
        names = [p.name for p in entries(part) if numeric(p.name) and folder(p)]
        require(all(re.fullmatch(r'0|[1-9][0-9]{0,9}', n) for n in names),
                '发现非标准稳态时间目录，不能确定步序。')
        saved.append(set(map(int, names)))
    if step is None:
        latest = {max(seq, default=None) for seq in saved}
        require(len(latest) == 1 and None not in latest, '各分区最新保存步不一致。')
        step = latest.pop()
    require(type(step) is int and step > 0 and all(step in seq for seq in saved),
            '请选择所有分区均已保存的正整数步。')
    expected = 0
    for part in parts:
        for name in ('U', 'p', 'p_rgh', 'k', 'omega'):
            require(regular(part / str(step) / name), '所选步的关键场缺失。')
        address = part/'constant/polyMesh/cellProcAddressing'
        require(regular(address), '缺少分区单元索引。')
        with address.open('rb') as stream:
            header = stream.read(4096)
        match = re.search(rb'(?m)^\s*(\d+)\s*\(', header)
        require(match and b'label=32;scalar=64' in header, '仅支持 label32/scalar64 的分区场。')
        expected += int(match[1])
    data = worker('fields', root, step=step)
    require(expected == data['cells'] and before == scan(root), '分区单元数不符或场在读取期间改变。')
    data['partitions'] = len(parts)
    return data
