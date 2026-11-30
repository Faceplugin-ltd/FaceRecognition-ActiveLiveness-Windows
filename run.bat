@echo off
setlocal
cd /d "%~dp0"

set "REC=%~dp0libs\recognition\cpu"
set "LIV=%~dp0libs\liveness\cpu"

if not exist "%REC%\FaceRecognitionSDK.dll" goto :need_recognition
if not exist "%REC%\far.fpk" goto :need_recognition
if not exist "%LIV%\FaceLivenessSDK.dll" goto :need_liveness
if not exist "%LIV%\fal.fpk" goto :need_liveness
goto :ready

:need_recognition
echo ERROR: .\libs\recognition\cpu\ is missing the Face Recognition runtime.
echo.
echo Need:
echo   .\libs\recognition\cpu\FaceRecognitionSDK.dll
echo   .\libs\recognition\cpu\facerec.dll
echo   .\libs\recognition\cpu\far.fpk
echo.
exit /b 1

:need_liveness
echo ERROR: .\libs\liveness\cpu\ is missing the Face Liveness runtime.
echo.
echo Need:
echo   .\libs\liveness\cpu\FaceLivenessSDK.dll
echo   .\libs\liveness\cpu\facerec.dll
echo   .\libs\liveness\cpu\fal.fpk
echo.
exit /b 1

:ready
if not defined LICENSE set "LICENSE=%~dp0license.txt"
if not defined PORT set "PORT=8094"
rem Both runtimes ship their own copies of onnxruntime and the MSVC runtime; each
rem directory is on PATH so either can resolve its own.
set "PATH=%REC%;%LIV%;%PATH%"

rem The camera only works on localhost or over HTTPS, so the demo serves TLS by
rem default and listens on every interface: that is what lets a phone on the same
rem network run the check. Set FACESDK_HTTPS=0 for plain HTTP on this machine only.
if not defined FACESDK_BIND_HOST set "FACESDK_BIND_HOST=0.0.0.0"
if not defined FACESDK_HTTPS set "FACESDK_HTTPS=1"

echo Starting Face Recognition + Liveness demo on port %PORT% ...
if "%FACESDK_HTTPS%"=="0" (
  echo Open http://127.0.0.1:%PORT%/ when it is ready.
  echo Remote browsers need HTTPS before they can use the camera.
) else (
  echo Open https://localhost:%PORT%/ on this machine,
  echo or https://^<this-machine-ip^>:%PORT%/ from another device.
  echo Accept the browser certificate warning the first time.
)
python app.py
exit /b %ERRORLEVEL%
