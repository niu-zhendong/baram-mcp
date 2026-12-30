"""Local MCP protocol and read-only guarantees, with generated fixtures."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from baram_mcp import native, server


class Protocol(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()/'example.bf'
        self.case = self.project/'case'
        self.control = self.case/'system/controlDict'
        self.control.parent.mkdir(parents=True)
        self.control.write_text('application simpleFoam;\n', encoding='utf8')
        self.session = server.Session(self.project)

    def rpc(self, method, **params):
        return self.session.dispatch(dict(jsonrpc='2.0', id=5, method=method, params=params))

    def start(self, version='2025-11-25'):
        self.assertEqual(self.rpc('tools/list')['error']['code'], -32002)
        hello = self.rpc('initialize', protocolVersion=version)['result']
        self.assertEqual(hello['protocolVersion'], version)
        self.session.dispatch(dict(jsonrpc='2.0', method='notifications/initialized'))

    def test_opt_in(self):
        self.start()
        tools = self.rpc('tools/list')['result']['tools']
        self.assertTrue({'mesh_quality', 'iteration_windows'} <= self.session.methods.keys())
        self.assertTrue(all(t['annotations']['readOnlyHint'] for t in tools))
        self.assertFalse({'native_project','field_summary','solver_probe'} & self.session.methods.keys())
        with patch.object(server, 'probe') as simulation:
            s = server.Session(self.project, native=True, diagnostics=True)
            self.assertTrue({'native_project','field_summary','solver_probe'} <= s.methods.keys())
            simulation.assert_not_called()
        self.assertNotIn('native_project', server.Session(self.case, native=True).methods)

    def test_non_utf8_output_and_parse_recovery(self):
        def packet(method, ident, **params):
            return json.dumps(dict(jsonrpc='2.0', id=ident, method=method, params=params)).encode()
        msg = b'\n'.join([b'\xff',b'{"method":"bad","method":"ping"}',
                            packet('initialize',7,protocolVersion='2025-06-18'),
                            b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
                            packet('tools/call',8,name='case_status')])+b'\n'
        proc = subprocess.run([sys.executable,'-B','-m','baram_mcp','--case',str(self.project)],
                              input=msg,capture_output=True,check=True,timeout=15,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        replies = [json.loads(l) for l in proc.stdout.splitlines()]
        self.assertEqual([m['id'] for m in replies],[None,None,7,8])
        self.assertEqual(replies[0]['error']['code'],-32700)
        self.assertEqual(replies[1]['error']['code'],-32700)
        data = replies[-1]['result']
        self.assertEqual(json.loads(data['content'][0]['text']),data['structuredContent'])
        self.assertEqual(data['structuredContent']['application'],'simpleFoam')

    def test_legacy_and_invalid_args(self):
        self.start('2024-11-05')
        result = self.rpc('tools/call',name='case_status')['result']
        self.assertNotIn('structuredContent', result)
        for tool, params in [('case_status', dict(path='../')), ('force_history', dict(window=True)),
                             ('force_history', dict(window=201)), ('force_history', dict(monitor='../case')),
                             ('iteration_windows', dict(window=101)), ('iteration_windows', dict(monitor='a/b')),
                             ('mesh_quality', dict(path='x')), ('solver_probe', {}), ('unknown', {})]:
            self.assertEqual(self.rpc('tools/call', name=tool, arguments=params)['error']['code'],-32602)

    def test_immutable(self):
        self.start()
        before = {p:p.read_bytes() for p in self.case.rglob('*') if p.is_file()}
        for tool in self.session.methods:
            result = self.rpc('tools/call', name=tool)['result']
            self.assertFalse(result['isError'], tool)
        after = {p:p.read_bytes() for p in self.case.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_invalid_case(self):
        for path in (Path('relative'), self.project/'..'/'example.bf', self.case/'system'):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                server.parse(['--case',str(path)])

    def test_reject_unsafe_files(self):
        original = Path.lstat
        for links, attrs in [(2,0),(1,0x400)]:
            def mocked(path):
                info = original(path)
                if path != self.control:
                    return info
                return SimpleNamespace(st_mode=info.st_mode,st_nlink=links,st_file_attributes=attrs)
            with patch.object(Path,'lstat',mocked), self.assertRaises(native.Refused):
                native.scan(self.project)

    def test_mismatched_partitions(self):
        (self.case/'case.foam').touch()
        for i,t in enumerate((12,13)):
            (self.case/f'processor{i}'/str(t)).mkdir(parents=True)
        with patch.object(native,'worker') as worker, self.assertRaises(native.Refused):
            native.field_summary(self.project)
        worker.assert_not_called()

    def test_native_copy(self):
        src = self.project/'configuration.h5'
        src.write_bytes(b'synthetic')
        def worker(mode, directory):
            self.assertEqual(mode,'config')
            self.assertNotEqual(directory,self.project)
            self.assertEqual((directory/'configuration.h5').read_bytes(),b'synthetic')
            (directory/'configuration').write_bytes(b'scratch')
            return {}
        with patch.object(native,'worker',side_effect=worker):
            self.assertIsNone(native.native_project(self.project)['scratch_matches_saved'])
        self.assertFalse((self.project/'configuration').exists())
        self.assertEqual(src.read_bytes(),b'synthetic')


if __name__ == '__main__':
    unittest.main()
