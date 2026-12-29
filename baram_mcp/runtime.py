"""Optional fixed-argument BARAM startup diagnostics on Windows."""
import os
from pathlib import Path
import subprocess

from .native import Refused, require
from .reader import regular, folder
from .wincheck import check_command, diagnose_probes

BARAM = Path(r'C:\Program Files\BARAM')
FOAM = BARAM/'solvers/openfoam'
MPI = Path(r'C:\Program Files\Microsoft MPI\Bin\mpiexec.exe')
SOLVER = FOAM/'bin/buoyantSimpleNFoam.exe'


def environment():
    e = {k:v for k,v in os.environ.items() if k.upper() in {
        'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
        'TEMP', 'TMP', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMDATA', 'PROCESSOR_ARCHITECTURE',
        'NUMBER_OF_PROCESSORS', 'PATHEXT', 'COMPUTERNAME', 'USERNAME', 'USERDOMAIN'}}
    windir = Path(e.get('SystemRoot', r'C:\Windows'))
    e.update(WM_PROJECT_DIR=FOAM.as_posix(), FOAM_ETC=(FOAM/'etc').as_posix(),
             FOAM_LIBBIN=(FOAM/'lib').as_posix(), FOAM_APPBIN=(FOAM/'bin').as_posix(),
             OMP_NUM_THREADS='1', FOAM_SIGFPE='true',
             PATH=os.pathsep.join(map(str,(FOAM/'lib/msmpi', FOAM/'bin', FOAM/'lib', BARAM/'solvers/mingw64/bin',
                              MPI.parent, windir/'System32', windir))))
    return e


def diagnose(exc):
    code = getattr(exc, 'winerror', None)
    if code == 623:
        return 'Windows 623：系统 DLL 重定位冲突，未更改系统或安装文件。'
    if isinstance(exc, subprocess.TimeoutExpired):
        return '检查超时，未提交算例。'
    if isinstance(exc, Refused):
        return str(exc)
    return f'后台执行失败 {type(exc).__name__}，系统代码 {code or getattr(exc,"errno",None)}。'


def probe():
    result = {'ready':False, 'mode':'Windows local MS-MPI', 'solver':str(SOLVER),
              'mpi':str(MPI), 'calculation_started':False}
    if os.name != 'nt':
        return dict(result, issue='本环境不是 Windows，无法核对本机 BARAM 26.3。')
    try:
        require(all(regular(p) for p in (SOLVER, MPI, BARAM/'BaramFlow.exe'))
                and folder(FOAM/'etc'), '缺少默认目录中的 BARAM 或 Microsoft MPI。')
        ps = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        dll = FOAM/'lib/msmpi/libPstream.dll'
        require(regular(dll), '未找到 BARAM 自带的 MS-MPI 通信库。')
        result['pstream'] = str(dll)
        env = environment()
        meta, version = check_command([ps,'-NoProfile','-NonInteractive','-Command',
            "(Get-Item -LiteralPath 'C:/Program Files/BARAM/BaramFlow.exe').VersionInfo.ProductVersion"],
            env, BARAM)
        require(meta['ok'] and version.strip() == '26.3.0', '无法确认本机 BARAM 26.3.0。')
        result['version'] = version.strip()
        result.update(diagnose_probes(SOLVER, MPI, env, BARAM))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        result['issue'] = diagnose(exc)
    return result
