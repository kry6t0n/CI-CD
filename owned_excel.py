"""Track and clean up only Excel processes created by a rehearsal child."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path


class FileTime(ctypes.Structure):
    _fields_=[('low',wintypes.DWORD),('high',wintypes.DWORD)]


def existing_excel_pids():
    class Entry(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('usage',wintypes.DWORD),('pid',wintypes.DWORD),
                  ('heap',ctypes.c_size_t),('module',wintypes.DWORD),('threads',wintypes.DWORD),
                  ('parent',wintypes.DWORD),('priority',wintypes.LONG),('flags',wintypes.DWORD),('name',wintypes.WCHAR*260)]
    dll=api()
    dll.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD];dll.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    for method in ('Process32FirstW','Process32NextW'):
        fn=getattr(dll,method);fn.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)];fn.restype=wintypes.BOOL
    handle=dll.CreateToolhelp32Snapshot(2,0)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry=Entry();entry.size=ctypes.sizeof(entry);found=set()
        available=dll.Process32FirstW(handle,ctypes.byref(entry))
        while available:
            if entry.name.lower()=='excel.exe':found.add(entry.pid)
            available=dll.Process32NextW(handle,ctypes.byref(entry))
        return found
    finally:dll.CloseHandle(handle)


def api():
    if os.name!='nt':raise ValueError('Windows process identity required')
    dll=ctypes.WinDLL('kernel32',use_last_error=True)
    dll.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];dll.OpenProcess.restype=wintypes.HANDLE
    dll.GetProcessTimes.argtypes=[wintypes.HANDLE,*([ctypes.POINTER(FileTime)]*4)];dll.GetProcessTimes.restype=wintypes.BOOL
    dll.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    dll.QueryFullProcessImageNameW.restype=wintypes.BOOL
    dll.CloseHandle.argtypes=[wintypes.HANDLE];dll.CloseHandle.restype=wintypes.BOOL
    dll.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD];dll.WaitForSingleObject.restype=wintypes.DWORD
    dll.TerminateProcess.argtypes=[wintypes.HANDLE,wintypes.UINT];dll.TerminateProcess.restype=wintypes.BOOL
    return dll


def identity(dll,handle):
    created,exited,kernel,user=FileTime(),FileTime(),FileTime(),FileTime()
    if not dll.GetProcessTimes(handle,ctypes.byref(created),ctypes.byref(exited),ctypes.byref(kernel),ctypes.byref(user)):
        raise ctypes.WinError(ctypes.get_last_error())
    name=ctypes.create_unicode_buffer(32768);size=wintypes.DWORD(len(name))
    if not dll.QueryFullProcessImageNameW(handle,0,name,ctypes.byref(size)):raise ctypes.WinError(ctypes.get_last_error())
    return (created.high<<32)|created.low,Path(name.value).name.lower()


def record(work,pid):
    dll=api();handle=dll.OpenProcess(0x1000,False,pid)
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    try:
        created,name=identity(dll,handle)
        if name!='excel.exe':raise ValueError('Unexpected COM application process')
        with (Path(work)/'owned-excel.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'pid':pid,'created':created})+'\n')
    finally:dll.CloseHandle(handle)


def stop(pid,created):
    dll=api();handle=dll.OpenProcess(0x101001,False,pid)
    if not handle:
        code=ctypes.get_last_error()
        if code==87:return False
        raise ctypes.WinError(code)
    try:
        # A terminated process can still have an open kernel handle but no image path.
        if dll.WaitForSingleObject(handle,0)==0:return False
        try:actual,name=identity(dll,handle)
        except OSError:
            if dll.WaitForSingleObject(handle,1000)==0:return False
            raise
        if actual!=created:return False
        if name!='excel.exe':raise ValueError('Refusing to stop a non-Excel process')
        if dll.WaitForSingleObject(handle,0)==0:return False
        if not dll.TerminateProcess(handle,0):
            error=ctypes.get_last_error()
            if error==5 and dll.WaitForSingleObject(handle,1000)==0:return False
            raise ctypes.WinError(error)
        if dll.WaitForSingleObject(handle,15000)!=0:raise TimeoutError('Owned Excel did not stop')
        return True
    finally:dll.CloseHandle(handle)


def cleanup(work):
    log=Path(work)/'owned-excel.jsonl'
    if not log.exists():return 0
    count=0
    for line in log.read_text(encoding='utf-8').splitlines():
        value=json.loads(line);count+=bool(stop(value['pid'],value['created']))
    return count
