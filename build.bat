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

"%CSC%" /nologo /target:winexe /optimize+ ^
    /win32icon:app.ico ^
    /out:CharlesTool.exe ^
    /r:System.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Core.dll ^
    /r:Renci.SshNet.dll ^
    /resource:Renci.SshNet.dll,SerialAssist.Renci.SshNet.dll ^
    /resource:app.ico,SerialAssist.app.ico ^
    MainForm.cs ProgCalc.cs

if %errorlevel%==0 (
    echo BUILD OK: CharlesTool.exe
) else (
    echo BUILD FAILED
    exit /b 1
)
