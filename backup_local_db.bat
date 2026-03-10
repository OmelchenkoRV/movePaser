@echo off
REM ================================================
REM Database Backup Script - Local Windows
REM ================================================
REM This script creates a PostgreSQL backup from your local database
REM and prepares it for transfer to VPS

echo ================================================
echo  Database Backup - Local to VPS
echo ================================================
echo.

REM Change to project directory
cd /d %~dp0

REM Configuration - EDIT THESE VALUES
set PGPASSWORD=your_local_postgres_password
set PG_BIN=C:\Program Files\PostgreSQL\18\bin
set DB_NAME=rightmove_scraper
set DB_USER=postgres
set DB_HOST=localhost

REM Generate timestamped backup filename
set TIMESTAMP=%date:~-4,4%%date:~-7,2%%date:~-10,2%_%time:~0,2%%time:~3,2%%time:~6,2%
set TIMESTAMP=%TIMESTAMP: =0%
set BACKUP_FILE=rightmove_backup_%TIMESTAMP%.sql

echo [1/4] Creating backup from local database...
echo   Database: %DB_NAME%
echo   File: %BACKUP_FILE%
echo.

"%PG_BIN%\pg_dump.exe" -h %DB_HOST% -U %DB_USER% -d %DB_NAME% > %BACKUP_FILE%

if errorlevel 1 (
    echo.
    echo ERROR: Backup failed!
    echo.
    echo Troubleshooting:
    echo   1. Check PostgreSQL is running
    echo   2. Verify PGPASSWORD is correct
    echo   3. Check PG_BIN path: %PG_BIN%
    echo.
    pause
    exit /b 1
)

echo [2/4] Backup created successfully!
dir %BACKUP_FILE%
echo.

REM Get file size
for %%A in (%BACKUP_FILE%) do set FILESIZE=%%~zA
echo   Size: %FILESIZE% bytes
echo.

REM Verify backup contains data
"%PG_BIN%\psql.exe" -h %DB_HOST% -U %DB_USER% -d %DB_NAME% -t -c "SELECT COUNT(*) FROM properties;" > temp_count.txt
set /p PROPERTY_COUNT=<temp_count.txt
del temp_count.txt

echo [3/4] Backup verification:
echo   Properties in local DB: %PROPERTY_COUNT%
echo.

echo [4/4] Next steps:
echo.
echo   OPTION A - Transfer via Git (recommended):
echo     git add %BACKUP_FILE%
echo     git commit -m "database backup %TIMESTAMP%"
echo     git push origin main
echo.
echo   OPTION B - Transfer via SCP:
echo     scp %BACKUP_FILE% root@your_vps_ip:/opt/movepaser/rightmove_backup.sql
echo.
echo   Then on VPS, run:
echo     cd /opt/movepaser
echo     ./restore_database.sh
echo.

pause
