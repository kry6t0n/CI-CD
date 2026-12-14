import os
import unittest
from unittest.mock import patch
from owned_excel import api,identity,stop,existing_excel_pids


class ExitRaceTests(unittest.TestCase):
    def test_exit_during_image_lookup(self):
        with patch('owned_excel.api') as api_mock, patch('owned_excel.identity',side_effect=OSError(31,'exited')):
            dll=api_mock.return_value
            dll.WaitForSingleObject.side_effect=[258,0]
            self.assertFalse(stop(1,2))
            dll.TerminateProcess.assert_not_called()
            dll.CloseHandle.assert_called_once()

    def test_live_process_lookup_error_still_blocks(self):
        with patch('owned_excel.api') as api_mock, patch('owned_excel.identity',side_effect=OSError(31,'unknown')):
            dll=api_mock.return_value
            dll.WaitForSingleObject.return_value=258
            with self.assertRaises(OSError):stop(1,2)
            dll.TerminateProcess.assert_not_called()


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


@unittest.skipUnless(os.name=='nt' and os.environ.get('DEPLOYKIT_NATIVE_EXCEL_TEST')=='1','opt-in Excel instance only')
class NativeExcelEnumerationTests(unittest.TestCase):
    def test_new_excel_instance_is_visible_in_preexisting_process_enumeration(self):
        import xlwings as xw
        app=xw.App(visible=False,add_book=False)
        try:self.assertIn(int(app.pid),existing_excel_pids())
        finally:app.quit()


if __name__=='__main__':unittest.main(verbosity=2)
