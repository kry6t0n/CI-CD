import os
import unittest
from owned_excel import api,identity,stop,existing_excel_pids


@unittest.skipUnless(os.name=='nt','Windows handles only')
class ExcelOwnershipTests(unittest.TestCase):
    def test_existing_excel_enumeration_is_read_only(self):
        self.assertIsInstance(existing_excel_pids(),set)

    def test_pid_reuse_and_non_excel_processes_are_never_terminated(self):
        dll=api();handle=dll.OpenProcess(0x1000,False,os.getpid())
        self.assertTrue(handle)
        try:created,name=identity(dll,handle)
        finally:dll.CloseHandle(handle)
        self.assertIn('python',name)
        self.assertFalse(stop(os.getpid(),created+1))
        with self.assertRaises(ValueError):stop(os.getpid(),created)


if __name__=='__main__':unittest.main(verbosity=2)
