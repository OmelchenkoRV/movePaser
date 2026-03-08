@echo off
REM Deploy property views and functions to the database

echo Deploying property views and functions...
echo.

REM Run the SQL file
psql -U postgres -d rightmove_scraper -f "%~dp0create_properties_view.sql"

echo.
echo Deployment complete!
echo.
echo You can now test with:
echo   SELECT * FROM properties_summary LIMIT 10;
echo   SELECT * FROM get_properties_by_town('Guildford');
echo.
pause
