@echo off
rem Build script - Charles Serial Tool
setlocal
cd /d "%~dp0"

set CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe
if not exist "%CSC%" set CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe
if not exist "%CSC%" (
    echo ERROR: csc.exe not found. Install .NET Framework 4.x.
    exit /b 1
)

rem Vendored NES core (NesCore, MIT, colinvella/EmuNes) - list its sources in a response file
set RSP=%TEMP%\nescore_sources.rsp
if exist "%RSP%" del /q "%RSP%"
for /r "%~dp0nescore" %%f in (*.cs) do echo "%%f">>"%RSP%"

"%CSC%" /nologo /target:winexe /optimize+ ^
    /win32icon:app.ico ^
    /out:CharlesToolBox.exe ^
    /r:System.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Core.dll ^
    /r:Renci.SshNet.dll ^
    /resource:Renci.SshNet.dll,SerialAssist.Renci.SshNet.dll ^
    /resource:app.ico,SerialAssist.app.ico ^
    @"%RSP%" MainForm.cs ProgCalc.cs NesPanel.cs DevPanel.cs DevEnum.cs UsbDeep.cs

if %errorlevel%==0 (
    echo BUILD OK: CharlesToolBox.exe
) else (
    echo BUILD FAILED
    exit /b 1
)
