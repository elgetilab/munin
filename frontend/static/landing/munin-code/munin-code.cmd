@echo off
rem munin-code-launcher
rem Munin Code launcher for Windows. Munin Code is Qwen Code (Apache-2.0,
rem https://github.com/QwenLM/qwen-code), unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.
rem Installed by install.ps1 as %USERPROFILE%\.munin-code\bin\munin-code.cmd.
rem Starts the bundled qwen directly; update, version, uninstall and the
rem daily update check are done by launcher\munin-code.ps1.
setlocal
set "MC_ROOT=%USERPROFILE%\.munin-code"
set "MC_PS1=%MC_ROOT%\launcher\munin-code.ps1"

if /i "%~1"=="update" goto :sub
if /i "%~1"=="version" goto :sub
if /i "%~1"=="uninstall" goto :uninstall

rem Update check at most once a day (the .ps1 enforces the 24 h).
if not exist "%MC_ROOT%\last-check" goto :check
forfiles /p "%MC_ROOT%" /m last-check /d -1 >nul 2>&1 && goto :check
goto :run

:check
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%MC_PS1%" __check

:run
if not exist "%MC_ROOT%\current" goto :broken
set /p MC_VER=<"%MC_ROOT%\current"
if not exist "%MC_ROOT%\app\%MC_VER%\qwen-code\bin\qwen.cmd" goto :broken
if not exist "%MC_ROOT%\key" goto :nokey
set /p MUNIN_API_KEY=<"%MC_ROOT%\key"
set "QWEN_HOME=%MC_ROOT%\home"
rem No "call": control passes to qwen.cmd and its exit code is ours.
"%MC_ROOT%\app\%MC_VER%\qwen-code\bin\qwen.cmd" %*

:broken
echo munin-code: Munin Code is not installed correctly. Run "munin-code update" or the install command from {{$name}} Settings again. 1>&2
exit /b 1

:nokey
echo munin-code: No {{$name}} API key found. Get a new install command in {{$name}}, Settings, Munin Code, and run it. 1>&2
exit /b 1

:sub
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%MC_PS1%" %*
exit /b %ERRORLEVEL%

:uninstall
rem One line on purpose: this file is deleted while it runs.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%MC_PS1%" %* & exit /b
