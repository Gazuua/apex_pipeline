:: ── Build pre-flight checks (called by build.bat scripts) ──────────
:: Usage: call "%~dp0apex_tools\build-preflight.bat"
:: Note: Do NOT use setlocal — vcvarsall environment must persist in caller.

:: Visual Studio vcvarsall.bat — VS 2022+ / Build Tools (must run first — cmake/ninja may be in VS tools PATH)
:: Paths may contain "(x86)": always quote %VSINSTALL% inside ( ) blocks, or cmd closes the block early.
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%VSWHERE%" (
    for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSINSTALL=%%i"
) else (
    set "VSINSTALL=C:\Program Files\Microsoft Visual Studio\2022\Community"
)
if not exist "%VSINSTALL%\VC\Auxiliary\Build\vcvarsall.bat" (
    echo Error: vcvarsall.bat not found at "%VSINSTALL%\VC\Auxiliary\Build\vcvarsall.bat"
    exit /b 1
)
:: vcvarsall's vcpkg extension (vcpkg-init.cmd) overwrites VCPKG_ROOT with the VS-bundled vcpkg.
:: An explicitly set VCPKG_ROOT must win, so save it and restore after vcvarsall.
set "APEX_USER_VCPKG_ROOT=%VCPKG_ROOT%"
:: Optional MSVC toolset pin (e.g. APEX_VCVARS_VER=14.44) so benchmark builds match the reference machine.
set "APEX_VCVARS_ARGS="
if defined APEX_VCVARS_VER set "APEX_VCVARS_ARGS=-vcvars_ver=%APEX_VCVARS_VER%"
call "%VSINSTALL%\VC\Auxiliary\Build\vcvarsall.bat" x64 %APEX_VCVARS_ARGS%
if errorlevel 1 (echo Error: vcvarsall.bat failed & exit /b 1)
set "APEX_VCVARS_ARGS="
if defined APEX_USER_VCPKG_ROOT set "VCPKG_ROOT=%APEX_USER_VCPKG_ROOT%"
set "APEX_USER_VCPKG_ROOT="

:: cmake check (after vcvarsall — cmake may be in VS tools PATH)
where cmake >nul 2>&1 || (echo Error: cmake not found ^(required: cmake ^>= 3.25^) & exit /b 1)
for /f "tokens=3" %%v in ('cmake --version 2^>^&1 ^| findstr /c:"cmake version"') do set CMAKE_VER=%%v
for /f "tokens=1,2 delims=." %%a in ("%CMAKE_VER%") do (
    if %%a LSS 3 (echo Error: cmake %CMAKE_VER% found, but ^>= 3.25 required & exit /b 1)
    if %%a EQU 3 if %%b LSS 25 (echo Error: cmake %CMAKE_VER% found, but ^>= 3.25 required & exit /b 1)
)

:: ninja check
where ninja >nul 2>&1 || (echo Error: ninja not found ^(required: ninja ^>= 1.11^) & exit /b 1)

:: VCPKG_ROOT check
if "%VCPKG_ROOT%"=="" set VCPKG_ROOT=%USERPROFILE%\vcpkg
if not exist "%VCPKG_ROOT%" (
    echo Error: VCPKG_ROOT path does not exist: "%VCPKG_ROOT%"
    exit /b 1
)
