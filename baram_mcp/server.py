"""Local single-project BARAM MCP server, UTF-8 JSON-RPC over stdio."""
import argparse
import json
from pathlib import Path
import re
import sys

from . import __version__ as VERSION
from .loads import crosscheck_loads
from .mesh_quality import mesh_quality
from .native import field_summary, native_project, Refused
from .reader import (TOOLS, VERSIONS, case_dir, coefficients, folder, patches,
                     regular, residuals, status)
from .restart import restart_audit
from .runtime import probe
from .settings import case_settings
from .trends import force_history
from .progress import run_progress
from .windows import iteration_windows


def valid(data, schema):
    if not isinstance(data, dict):
        return False
    props = schema['properties']
    if not set(schema.get('required', ())) <= data.keys() <= props.keys():
        return False
    for key, val in data.items():
        spec = props[key]
        if spec['type'] == 'array':
            if type(val) is not list or not spec['minItems'] <= len(val) <= spec['maxItems']:
                return False
            item = spec['items']
            if any(type(x) not in (int,float) or not item['minimum'] <= x <= item['maximum'] for x in val):
                return False
            if len(set(val)) != len(val):
                return False
            continue
        if type(val) is not {'string': str, 'boolean': bool, 'integer': int}[spec['type']]:
            return False
        if 'pattern' in spec and not re.fullmatch(spec['pattern'], val):
            return False
        if 'enum' in spec and val not in spec['enum']:
            return False
        if 'minimum' in spec and not spec['minimum'] <= val <= spec['maximum']:
            return False
    return True


def toolset(project, native=False, diagnostics=False):
    methods, specs = {}, {}

    def add(name, fn, desc, props=None, required=()):
        schema = dict(type='object', properties=props or {}, additionalProperties=False)
        if required:
            schema['required'] = list(required)
        specs[name] = dict(name=name, description=desc, inputSchema=schema,
                           annotations=dict(readOnlyHint=True, openWorldHint=False,
                                            destructiveHint=False, idempotentHint=True))
        methods[name] = fn

    for name, fn in zip(TOOLS, (status, patches, residuals, coefficients)):
        add(name, lambda fn=fn: fn(project), TOOLS[name])
    add('mesh_quality', lambda: mesh_quality(project),
        '读取单区域 checkMesh 日志，区分检查失败、来源不符、网格已更新和日志不完整。')
    add('case_settings', lambda: case_settings(project), '读取已导出的求解字典和力监测参考量，提示不支持的设置。')
    add('restart_audit', lambda: restart_audit(project), '逐步核对本机单区稳态日志、残差、监测器与全部分区。')
    monitor = dict(type='string', pattern=r'^[A-Za-z0-9_+.-]{1,120}$')
    add('iteration_windows', lambda **kw: iteration_windows(project, **kw),
        '按监测段比较相邻系数窗口，另列逐步首次初始残差的 P90 和峰值，不判定收敛。',
        {'window': dict(type='integer', minimum=2, maximum=100, default=20), 'monitor': monitor})
    add('force_history', lambda **kw: force_history(project, **kw),
        '按监测器和参考量串联可比较的逐步系数段，计算末窗口极差和续算变化。',
        {'window': dict(type='integer', minimum=2, maximum=200, default=20),
         'monitor': monitor})
    add('crosscheck_loads', lambda: crosscheck_loads(project),
        '用单监测器定密度算例的原始总力及总矩复算末步 Cd、Cl、CmPitch。')
    if native:
        add('field_summary', lambda **kw: field_summary(project, **kw),
            '用本机 BARAM 26.3 读取所有分区的内部场范围，默认最新共同保存步，各分区末步不一致则拒绝。',
            {'step': dict(type='integer', minimum=1, maximum=1000000000)})
        if project.suffix.lower() == '.bf':
            add('native_project', lambda: native_project(project),
                '用本机 BaramFlow 26.3 FileDB 在临时目录读取已保存 HDF5 设置。')
    add('run_progress', lambda: run_progress(project),
        '仅从日志识别当前或继承的计算进度、完整步、异常和记录归属，不推断进程存活。')
    if diagnostics:
        add('solver_probe', probe,
            '仅用帮助命令检查本机 BARAM 和 Microsoft MPI 的启动环境，不提交算例。')
    return specs, methods


def error(code, message, ident=None):
    return dict(jsonrpc='2.0', id=ident, error=dict(code=code, message=message))


class Session:
    def __init__(self, project, native=False, diagnostics=False):
        self.specs, self.methods = toolset(project, native, diagnostics)
        self.version = None
        self.initialized = False

    def dispatch(self, msg):
        if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or type(msg.get('method')) is not str:
            return error(-32600, 'Invalid request')
        method = msg['method']
        if 'id' not in msg:
            if method == 'notifications/initialized' and self.version:
                self.initialized = True
            return None
        ident, params = msg['id'], msg.get('params', {})
        if type(ident) not in (str, int):
            return error(-32600, 'Invalid id')
        if not isinstance(params, dict):
            return error(-32602, 'Invalid params', ident)
        if method == 'initialize':
            version = params.get('protocolVersion')
            if self.version or not isinstance(version, str):
                return error(-32602, 'Invalid initialization', ident)
            self.version = version if version in VERSIONS else VERSIONS[0]
            result = dict(protocolVersion=self.version, capabilities={'tools': {'listChanged': False}},
                          serverInfo=dict(name='baram-mcp', version=VERSION))
        elif method == 'ping':
            result = {}
        elif not self.initialized:
            return error(-32002, 'Initialize the session first', ident)
        elif method == 'tools/list':
            result = {'tools': list(self.specs.values())}
        elif method == 'tools/call':
            name, args = params.get('name'), params.get('arguments', {})
            if not isinstance(name, str) or name not in self.methods or not valid(args, self.specs[name]['inputSchema']):
                return error(-32602, 'Unknown tool or invalid arguments', ident)
            try:
                payload = self.methods[name](**args)
                text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
                if len(text.encode('utf8')) > 500000:
                    raise Refused('响应过大，请缩小时间窗口或指定监测器。')
                result = dict(content=[dict(type='text', text=text)], isError=False)
                if self.version in VERSIONS[:2]:
                    result['structuredContent'] = payload
            except Exception as exc:
                message = str(exc) if isinstance(exc, Refused) else '工具调用失败，请检查文件、格式与访问权限。'
                if sys.stderr is not None:
                    print('Tool failure:', name, type(exc).__name__, file=sys.stderr, flush=True)
                result = dict(content=[dict(type='text', text=message)], isError=True)
        else:
            return error(-32601, 'Method not found', ident)
        return dict(jsonrpc='2.0', id=ident, result=result)


def local(path):
    return (path.is_absolute() and '..' not in path.parts and
            not str(path).startswith(('\\\\', '//')) and folder(path))


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', type=Path, required=True,
                        help='Absolute path to a local .bf or exported OpenFOAM case directory')
    parser.add_argument('--native', action='store_true',
                        help='Read trusted projects with local Windows BARAM 26.3.0 components')
    parser.add_argument('--diagnostics', action='store_true',
                        help='Expose Windows solver_probe. No computation is submitted.')
    parser.add_argument('--resident-root', type=Path,
                        help='Opt into a trusted local resident mailbox, separate from the case')
    parser.add_argument('--version', action='version', version=VERSION)
    args = parser.parse_args(argv)
    project = args.case
    if not local(project) or not (regular(case_dir(project)/'system/controlDict') or
            (project.suffix.lower() == '.bf' and any(regular(project / n) for n in
                                                     ('configuration', 'configuration.h5')))):
        parser.error('须指定本机绝对路径，目录中应包含 BARAM 配置文件或已导出的 system/controlDict。')
    if args.native and sys.platform != 'win32':
        parser.error('原生接口仅支持 Windows 版 26.3.0。')
    session = Session(project, args.native, args.diagnostics)
    if args.resident_root:
        from .resident import Mailbox
        from .resident_mcp import attach
        root = args.resident_root
        if (not local(root) or root.resolve().is_relative_to(project.resolve())
                or project.resolve().is_relative_to(root.resolve())):
            parser.error('常驻端需要独立的现有本机专用目录。')
        attach(session,Mailbox(root))
    return session


def reject_number(_):
    raise ValueError('Non-finite number')


def unique_keys(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError('Duplicate key')
    return obj


def serve(session):
    for line in iter(lambda: sys.stdin.buffer.readline(65537), b''):
        if len(line) > 65536:
            return
        try:
            message = json.loads(line.decode('utf8'), parse_constant=reject_number,
                                 object_pairs_hook=unique_keys)
            response = session.dispatch(message)
        except (ValueError, RecursionError):
            response = error(-32700, 'Parse error', None)
        if response is not None:
            print(json.dumps(response, ensure_ascii=True, allow_nan=False), flush=True)


def main():
    serve(parse())


if __name__ == '__main__':
    main()
