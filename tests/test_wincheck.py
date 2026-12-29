"""Regression coverage for Windows diagnostics and result attribution. No solver calls."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from baram_mcp import runtime, wincheck


class Diagnosis(unittest.TestCase):
    def test_pstream_resolution(self):
        paths = runtime.environment()['PATH'].split(os.pathsep)
        if os.name == 'nt':
            self.assertEqual(Path(paths[0]),runtime.FOAM/'lib/msmpi')
        self.assertNotIn('dummy',paths[0])

    def test_623_from_process_and_from_mpi(self):
        ex = OSError()
        ex.winerror = 623
        launch = subprocess.CompletedProcess([],0,b'Microsoft MPI Startup Program')
        fail = subprocess.CompletedProcess([],4294967292,b'ERROR: failed to launch\nError (623) DLL')
        with patch('baram_mcp.wincheck.subprocess.run',side_effect=[ex,launch,fail]) as cmd, \
                patch('baram_mcp.wincheck.image_info',return_value=dict(relocations_stripped=True,has_relocations=False)), \
                patch('baram_mcp.wincheck.host_policy',return_value=dict(force_relocate_images=True,require_relocations=True)):
            data = wincheck.diagnose_probes('solver','mpi',{},Path.cwd())
        self.assertEqual(cmd.call_count,3)
        self.assertFalse(data['ready'])
        self.assertTrue(data['checks']['launcher']['ok'])
        self.assertEqual(data['checks']['parallel']['winerror'],623)
        self.assertIn('623',data['issue'])
        for call in cmd.call_args_list:
            self.assertEqual(call.args[0][-1],'-help')
            self.assertFalse(call.kwargs['shell'])

    def test_help_only_success(self):
        ok = 'buoyantSimpleNFoam 2412'
        with patch('baram_mcp.wincheck.image_info',return_value={}), \
                patch('baram_mcp.wincheck.check_command',side_effect=[({'ok':True},s) for s in (ok,'Microsoft MPI',ok)]):
            data = wincheck.diagnose_probes('a','b',{},Path.cwd())
        self.assertTrue(data['ready'])

    def test_timeout_and_incorrect_help(self):
        with patch('baram_mcp.wincheck.subprocess.run',side_effect=subprocess.TimeoutExpired('mpi',20)):
            check,_ = wincheck.check_command(['mpi'],{},Path.cwd())
        self.assertFalse(check['ok'])
        self.assertTrue(check['timeout'])
        with patch('baram_mcp.wincheck.image_info',return_value={}), \
                patch('baram_mcp.wincheck.check_command',side_effect=[({'ok':True},s) for s in ('','Microsoft MPI','')]):
            self.assertFalse(wincheck.diagnose_probes('a','b',{},Path.cwd())['ready'])
