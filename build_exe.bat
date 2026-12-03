@echo off
rem Builds "NWO Wiki Uploader.exe" (the GUI, no Python needed to run it) into this folder.
rem The exe reads config.yaml and credentials.ini from the folder it sits in, so keep those beside it.
rem Needs Python with requirements.txt installed, plus:  python -m pip install pyinstaller
cd /d "%~dp0"
rem The excludes keep out big packages a Python install may have that the uploader never uses.
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "NWO Wiki Uploader" ^
    --distpath . --workpath _build --specpath _build ^
    --exclude-module numpy --exclude-module pandas --exclude-module scipy --exclude-module numba ^
    --exclude-module llvmlite --exclude-module matplotlib --exclude-module pydantic --exclude-module rich ^
    --exclude-module lxml --exclude-module openpyxl --exclude-module jinja2 --exclude-module pygments ^
    --exclude-module IPython --exclude-module setuptools --exclude-module psutil --exclude-module fsspec ^
    --exclude-module pymupdf4llm --exclude-module pymupdf_layout --exclude-module win32com ^
    wiki_upload_gui.pyw
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)
echo.
echo Built "NWO Wiki Uploader.exe".
pause
