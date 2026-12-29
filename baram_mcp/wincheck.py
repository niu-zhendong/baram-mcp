"""Read-only loader diagnostics. No settings or executables are changed."""
import ctypes
import os
import re
import struct
import subprocess


def image_info(exe):
    with exe.open('rb') as src:
        data = src.read(4096)
    if len(data) < 64 or data[:2] != b'MZ':
        raise ValueError('Missing DOS header')
    pe, = struct.unpack_from('<I', data, 60)
    opt = pe + 24
    if (len(data) < opt+160 or data[pe:pe+4] != b'PE\0\0' or
            struct.unpack_from('<H', data, opt)[0] != 0x20b):
        raise ValueError('Missing PE32+ header')
    flags, = struct.unpack_from('<H', data, opt-2)
    base, = struct.unpack_from('<Q', data, opt+24)
    address, size = struct.unpack_from('<II', data, opt+112+5*8)
    return dict(base=hex(base), relocations_stripped=bool(flags & 1),
                has_relocations=bool(address and size), relocation_size=size)


def host_policy():
    if os.name != 'nt':
        return {}
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    get = api.GetProcessMitigationPolicy
    get.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    get.restype = ctypes.c_int
    current = api.GetCurrentProcess
    current.restype = ctypes.c_void_p
    flags = ctypes.c_uint32()
    if not get(current(), 1, ctypes.byref(flags), ctypes.sizeof(flags)):
        return {'read_error': ctypes.get_last_error()}
    return dict(force_relocate_images=bool(flags.value & 2),
                require_relocations=bool(flags.value & 8))


def check_command(argv, env, cwd):
    try:
        p = subprocess.run(list(map(str, argv)), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=env, cwd=cwd, timeout=20,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), shell=False)
    except OSError as ex:
        return dict(started=False, winerror=getattr(ex, 'winerror', None), ok=False), ''
    except subprocess.TimeoutExpired:
        return dict(started=True, timeout=True, ok=False), ''
    text = p.stdout.decode('utf8','replace')
    result = dict(started=True, returncode=p.returncode, ok=p.returncode == 0)
    if p.returncode == 623 or re.search(r'\b(?:win)?error\s*[\(:]?\s*623\b',text,re.I):
        result.update(winerror=623,ok=False)
    return result, text


def diagnose_probes(solver, mpi, env, cwd):
    image, policy = image_info(solver), host_policy()
    checks = {}
    for name, argv, markers in (
        ('direct', [solver, '-help'], ['buoyantSimpleNFoam','2412']),
        ('launcher', [mpi, '-help'], ['Microsoft MPI']),
        ('parallel', [mpi, '-n','1',solver,'-help'], ['buoyantSimpleNFoam','2412'])):
        record, text = check_command(argv, env, cwd)
        if record['ok'] and not all(t in text for t in markers):
            record.update(ok=False, unexpected_help=True)
        checks[name] = record
    ready = all(r['ok'] for r in checks.values())
    result = dict(ready=ready, image=image, host_aslr=policy, checks=checks,
                  help_ok=checks['direct']['ok'], mpi_help_ok=checks['parallel']['ok'])
    if not ready:
        if any(r.get('winerror') == 623 for r in checks.values()):
            mismatch = (image['relocations_stripped'] and not image['has_relocations']
                        and policy.get('force_relocate_images') and policy.get('require_relocations'))
            result['issue'] = ('Windows 623，当前进程要求映像可重定位，求解器缺少重定位表。'
                               if mismatch else 'Windows 623，系统报告映像重定位冲突。')
        else:
            result['issue'] = '启动检查未通过，详见 checks 中的独立记录。'
    return result
