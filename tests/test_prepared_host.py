"""Synthetic cases only. No solver, filesystem outside a temporary directory or actual MPI."""
import pickle
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock
from examples import prepared_host as h


class Prepared(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.src=self.base/'inputs/a0_v10'
        self.dest=self.base/'out'
        self.dest.mkdir()
        (self.src/'system').mkdir(parents=True)
        self.ctl=self.src/'system/controlDict'
        self.ctl.write_bytes(b'stopAt endTime;\n')
        self.index,self.pin=h.inventory(self.src.parent)
        self.run=h.callback(self.index,self.dest)

    def test_pinning(self):
        self.ctl.write_bytes(b'stopAt writeNow;\n')
        self.assertNotEqual(h.inventory(self.src.parent)[1],self.pin)
        with patch.object(h.subprocess,'Popen') as p:
            for ang in (0,1):
                with self.assertRaises(h.Refused):
                    self.run(ang,10,lambda:False)
            p.assert_not_called()

    def test_reject_dynamic(self):
        for data in ('#include "foo"\n','libs (other);','type codedFixedValue;'):
            self.ctl.write_text(data)
            with self.assertRaises(h.Refused):
                h.literal(self.ctl,True)
        (self.src/'run.cmd').touch()
        with self.assertRaises(h.Refused):
            h.inventory(self.src.parent)

    def test_cancel_copies_only(self):
        proc=Mock(returncode=0)
        proc.poll.side_effect=[None,0]
        with patch.object(h.subprocess,'Popen',return_value=proc) as popen, \
                patch.object(h.subprocess,'CREATE_NO_WINDOW',0,create=True), \
                patch.object(h,'check_case',return_value=6):
            self.run(0,10,Mock(side_effect=[False,True]))
            self.assertEqual(popen.call_args.args[0],[str(h.MPI),'-n','6',str(h.SOLVER),'-parallel'])
            self.assertFalse(popen.call_args.kwargs['shell'])
            self.assertEqual(self.ctl.read_bytes(),b'stopAt endTime;\n')
            self.assertEqual((popen.call_args.kwargs['cwd']/'system/controlDict').read_bytes(),
                             b'stopAt writeNow;\n')

    def test_verify(self):
        audit=dict(run_verified=True,solver_reported_convergence=True,start_time=0,n_procs=8,
                   processor_count=8,new_steps=21,latest_time=21)
        load=dict(matched=True,segment=0,time=21,reported={'Cl':.2})
        log=dict(normal_end=True,latest_complete_step=21)
        with patch.object(h,'restart_audit',return_value=audit),patch.object(h,'run_progress',return_value=log),\
                patch.object(h,'crosscheck_loads',return_value=load):
            self.assertTrue(h.verified(self.dest, 8)['ok'])
            with self.assertRaises(h.Refused):
                h.verified(self.dest, 6)
            for record,key,bad in ((audit,'solver_reported_convergence',False),(log,'normal_end',False),
                                   (load,'matched',False),(load,'time',20)):
                with patch.dict(record,{key:bad}),self.assertRaises(h.Refused):
                    h.verified(self.dest, 8)

    def test_partition_count(self):
        dictionary = self.src/'system/decomposeParDict'
        for rank in range(8):
            (self.src/f'processor{rank}').mkdir()
            if rank:
                dictionary.write_text(f'numberOfSubdomains {rank + 1};', encoding='ascii')
                self.assertEqual(h.partition_count(self.src), rank + 1)
        for count in ("1", "2", "08", "9", "12", "8.0", "8 extra"):
            dictionary.write_text(f'numberOfSubdomains {count};', encoding='ascii')
            with self.subTest(count=count), self.assertRaises(h.Refused):
                h.partition_count(self.src)
        dictionary.write_text('numberOfSubdomains 8;', encoding='ascii')
        (self.src/'processor3').rename(self.src/'processor8')
        with self.assertRaises(h.Refused):
            h.partition_count(self.src)

    def test_spawn_compatible_callback_retains_pins(self):
        restored = pickle.loads(pickle.dumps(self.run))
        self.ctl.write_bytes(b'stopAt writeNow;\n')
        with patch.object(h.subprocess, 'Popen') as proc, self.assertRaises(h.Refused):
            restored(0, 10, lambda: False)
        proc.assert_not_called()

    def test_prepared_case_uses_declared_ranks(self):
        self.ctl.write_text(
            'application buoyantSimpleNFoam; startFrom latestTime; startTime 0;\n'
            'stopAt endTime;\nrunTimeModifiable yes; deltaT 1; endTime 20;\n'
            'functions { force { type forces; } info { type solverInfo; } '
            'coeff { type forceCoeffs; magUInf 10; dragDir (1 0 0); liftDir (0 1 0); } }',
            encoding='ascii')
        (self.src/'system/decomposeParDict').write_text('numberOfSubdomains 2;', encoding='ascii')
        for rank in range(2):
            part = self.src/f'processor{rank}'
            (part/'0').mkdir(parents=True)
            (part/'constant/polyMesh').mkdir(parents=True)
            for name in ('k', 'omega', 'p', 'p_rgh', 'T', 'nut'):
                (part/'0'/name).write_text('internalField uniform 1;', encoding='ascii')
            (part/'0/U').write_text('internalField uniform (10 0 0);', encoding='ascii')
            for name in ('points', 'boundary', 'faces', 'owner', 'neighbour'):
                (part/'constant/polyMesh'/name).write_bytes(b'fixture')
        self.assertEqual(h.check_case(self.src, 0, 10), 2)
        with self.assertRaises(h.Refused):
            h.check_case(self.src, 1, 10)
