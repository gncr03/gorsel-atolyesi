@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==================================================
echo    GORSEL ATOLYESI  -  baslatiliyor...
echo ==================================================
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo [HATA] Python bulunamadi.
  echo Lutfen https://www.python.org/downloads/ adresinden Python kurun
  echo ve kurulumda "Add Python to PATH" secenegini isaretleyin.
  echo.
  pause
  exit /b 1
)
echo Sunucu baslatiliyor, tarayici birazdan otomatik acilacak...
echo (Kapatmak icin bu pencereyi kapatabilirsiniz.)
echo.
python server.py 8080
pause
