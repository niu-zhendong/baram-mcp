# Runs the adjacent, fixed worker in the installed BARAM runtime. No solver or GUI.
$ErrorActionPreference = 'Stop'
$runtime = 'C:\Program Files\BARAM'
$libs = Join-Path $runtime 'lib'
$ver = (Get-Item -LiteralPath (Join-Path $runtime 'BaramFlow.exe')).VersionInfo.ProductVersion
if ($ver -ne '26.3.0' -or ![Environment]::Is64BitProcess) { throw 'BARAM 26.3.0 x64 required' }
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONNOUSERSITE='1'
$env:PYTHONUTF8='1'
$env:OPENBLAS_NUM_THREADS='1'
$env:PATH="$runtime;$libs;$libs\vtkmodules;$libs\h5py;$libs\numpy.libs;$libs\PySide6;$env:SystemRoot\System32;$env:SystemRoot"
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BaramLocal {
  const string py=@"C:\Program Files\BARAM\python311.dll";
  [DllImport(py, CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Unicode)]
  public static extern void Py_SetPath(string path);
  [DllImport(py, CallingConvention=CallingConvention.Cdecl)]
  public static extern void Py_InitializeEx(int installSignals);
  [DllImport(py, CallingConvention=CallingConvention.Cdecl)]
  public static extern int PyRun_SimpleString([MarshalAs(UnmanagedType.LPUTF8Str)] string text);
  [DllImport(py, CallingConvention=CallingConvention.Cdecl)]
  public static extern int Py_FinalizeEx();
}
'@
$worker = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'native_worker.py') -Encoding UTF8 -Raw
[BaramLocal]::Py_SetPath("$libs;$libs\library.zip;$runtime")
[BaramLocal]::Py_InitializeEx(0)
try { $code = [BaramLocal]::PyRun_SimpleString($worker) }
finally { [void][BaramLocal]::Py_FinalizeEx() }
if ($code -ne 0) { throw 'Native worker failed' }
