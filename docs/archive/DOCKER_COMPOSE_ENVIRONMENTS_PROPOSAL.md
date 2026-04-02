# Docker Compose Environment Configuration Proposal

## Objective

Implement environment detection in Docker Compose to support two environments:
1. **Local** - Development and testing on Windows/Mac/Linux
2. **Production** - IONOS VPS deployment

**Key requirement**: PostgreSQL runs OUTSIDE Docker in both environments.

---

## Table of Contents

1. [Current State](#current-state)
2. [Proposed Solution](#proposed-solution)
3. [Implementation Strategy](#implementation-strategy)
4. [File Structure](#file-structure)
5. [Configuration Files](#configuration-files)
6. [Environment Detection](#environment-detection)
7. [PostgreSQL Connection](#postgresql-connection)
8. [Migration Steps](#migration-steps)
9. [Testing Strategy](#testing-strategy)
10. [Rollback Plan](#rollback-plan)

---

## Current State

### Current docker-compose.yml

```yaml
services:
  postgres:
    image: postgres:15
    container_name: rightmove_postgres
    # PostgreSQL runs IN Docker

  postgres_worker:
    build: .
    container_name: rightmove_worker
    depends_on:
      - postgres
    environment:
      - DB_HOST=postgres  # Points to Docker container
```

**Problems**:
- PostgreSQL in Docker (harder to manage, backup, performance)
- Single configuration for all environments
- No environment-specific settings

---

## Proposed Solution

### Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Docker Compose Setup                      │
├─────────────────────────────────────────────────────────────┤
│                                                               │
│  ┌──────────────────┐         ┌──────────────────┐          │
│  │  Environment     │         │  Base Config     │          │
│  │  Detection       │────────▶│  docker-compose  │          │
│  │  (.env)          │         │  .yml            │          │
│  └──────────────────┘         └──────────────────┘          │
│           │                            │                     │
│           │                            │                     │
│           ├────────────┬───────────────┤                     │
│           │            │               │                     │
│           ▼            ▼               ▼                     │
│  ┌────────────┐  ┌─────────┐  ┌──────────────┐             │
│  │  Local     │  │  Prod   │  │   Common     │             │
│  │  Override  │  │  Override│  │   Services   │             │
│  └────────────┘  └─────────┘  └──────────────┘             │
│                                                               │
└─────────────────────────────────────────────────────────────┘
                         │
                         │ Connects to
                         ▼
              ┌──────────────────────┐
              │  External PostgreSQL │
              │  (Outside Docker)    │
              │                      │
              │  Local: localhost    │
              │  Prod: postgres.vps  │
              └──────────────────────┘
```

### Strategy: Docker Compose Override Pattern

Use Docker Compose's built-in override mechanism:

1. **docker-compose.yml** - Base configuration (common to both)
2. **docker-compose.local.yml** - Local development overrides
3. **docker-compose.prod.yml** - Production overrides
4. **.env** or **.env.local** / **.env.prod** - Environment variables

---

## Implementation Strategy

### Approach 1: Multiple Compose Files (Recommended)

**Files**:
- `docker-compose.yml` - Base configuration
- `docker-compose.local.yml` - Local overrides
- `docker-compose.prod.yml` - Production overrides
- `.env.local` - Local environment variables
- `.env.prod` - Production environment variables

**Usage**:
```bash
# Local development
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d

# Production
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

**Pros**:
- ✅ Clear separation of environments
- ✅ No environment detection logic needed
- ✅ Docker Compose native feature
- ✅ Easy to understand and maintain

**Cons**:
- ❌ Requires explicit file specification
- ❌ Longer commands

### Approach 2: Environment Variable Detection

**Files**:
- `docker-compose.yml` - Single file with conditional logic
- `.env` - Contains `DEPLOY_ENV=local` or `DEPLOY_ENV=prod`

**Usage**:
```bash
# Set environment
export DEPLOY_ENV=local

# Run (single command)
docker compose up -d
```

**Pros**:
- ✅ Single command
- ✅ Automatic environment detection
- ✅ Less files to manage

**Cons**:
- ❌ Complex YAML with conditionals (limited support)
- ❌ Harder to read and maintain

### Approach 3: Wrapper Script (Hybrid)

**Files**:
- `docker-compose.yml` - Base
- `docker-compose.local.yml` - Local
- `docker-compose.prod.yml` - Production
- `docker-compose.sh` - Wrapper script

**Wrapper Script**:
```bash
#!/bin/bash
# docker-compose.sh - Automatically selects environment

if [ -f ".env.local" ]; then
    COMPOSE_FILES="-f docker-compose.yml -f docker-compose.local.yml"
    ENV_FILE=".env.local"
elif [ -f ".env.prod" ]; then
    COMPOSE_FILES="-f docker-compose.yml -f docker-compose.prod.yml"
    ENV_FILE=".env.prod"
else
    echo "Error: No .env.local or .env.prod found"
    exit 1
fi

docker compose --env-file "$ENV_FILE" $COMPOSE_FILES "$@"
```

**Usage**:
```bash
# Simple commands
./docker-compose.sh up -d
./docker-compose.sh down
./docker-compose.sh logs -f
```

**Pros**:
- ✅ Best of both approaches
- ✅ Simple commands
- ✅ Clear separation
- ✅ Automatic environment detection

**Cons**:
- ❌ Requires wrapper script (extra file)
- ❌ Need to make script executable

---

## Recommended: Approach 3 (Wrapper Script)

This provides the best balance of simplicity and clarity.

---

## File Structure

```
movePaser/
├── docker-compose.yml           # Base configuration
├── docker-compose.local.yml     # Local development overrides
├── docker-compose.prod.yml      # Production overrides
├── docker-compose.sh            # Wrapper script (auto-detects environment)
├── docker-compose.bat           # Windows wrapper script
├── .env.local.example           # Example local environment
├── .env.prod.example            # Example production environment
├── .env.local                   # Local environment (gitignored)
├── .env.prod                    # Production environment (gitignored)
├── .gitignore                   # Ignore .env.* files
└── Dockerfile                   # Worker container
```

---

## Configuration Files

### 1. docker-compose.yml (Base)

**Common services for both environments**:

```yaml
version: '3.8'

services:
  # MinIO - Same in both environments
  minio:
    image: minio/minio:latest
    container_name: rightmove_minio
    restart: always
    environment:
      MINIO_ROOT_USER: ${MINIO_ROOT_USER}
      MINIO_ROOT_PASSWORD: ${MINIO_ROOT_PASSWORD}
    command: server /data --console-address ":9001"
    volumes:
      - minio_data:/data
    ports:
      - "${MINIO_PORT:-9000}:9000"
      - "${MINIO_CONSOLE_PORT:-9001}:9001"
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:9000/minio/health/live"]
      interval: 30s
      timeout: 20s
      retries: 3

  # Worker - Partially shared, overridden per environment
  postgres_worker:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: rightmove_worker
    restart: always
    environment:
      # Database connection (external PostgreSQL)
      - DB_HOST=${DB_HOST}
      - DB_PORT=${DB_PORT:-5432}
      - DB_NAME=${DB_NAME}
      - DB_USER=${DB_USER}
      - DB_PASSWORD=${DB_PASSWORD}

      # MinIO configuration
      - MINIO_ENDPOINT=${MINIO_ENDPOINT}
      - MINIO_ROOT_USER=${MINIO_ROOT_USER}
      - MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD}
      - MINIO_BUCKET_NAME=${MINIO_BUCKET_NAME}
      - MINIO_SECURE=${MINIO_SECURE:-false}

      # SMTP configuration
      - SMTP_HOST=${SMTP_HOST}
      - SMTP_PORT=${SMTP_PORT}
      - SMTP_USER=${SMTP_USER}
      - SMTP_PASSWORD=${SMTP_PASSWORD}
      - SMTP_FROM_EMAIL=${SMTP_FROM_EMAIL}
      - SMTP_FROM_NAME=${SMTP_FROM_NAME}

      # Application settings
      - PYTHONUNBUFFERED=1
      - TZ=${TZ:-Europe/London}
      - SCRAPER_HEADLESS=${SCRAPER_HEADLESS:-true}
      - SCRAPER_DEBUG_HTML=${SCRAPER_DEBUG_HTML:-false}
    volumes:
      - ./:/app
      - /app/.venv

volumes:
  minio_data:
    driver: local
```

### 2. docker-compose.local.yml (Local Development)

**Local-specific overrides**:

```yaml
version: '3.8'

services:
  postgres_worker:
    # Development-specific settings
    restart: "no"  # Don't auto-restart in dev

    # Mount code as volume for live reload
    volumes:
      - ./:/app
      - /app/.venv
      - /app/__pycache__

    # Override environment for local
    environment:
      - DB_HOST=host.docker.internal  # Access host PostgreSQL from Docker
      - SCRAPER_HEADLESS=false        # Show browser in dev
      - SCRAPER_DEBUG_HTML=true       # Save debug HTML
      - PYTHONDONTWRITEBYTECODE=1     # Don't create .pyc files

    # Allow access to host network (for PostgreSQL)
    extra_hosts:
      - "host.docker.internal:host-gateway"

    # Expose ports for debugging
    ports:
      - "5678:5678"  # Python debugger port

    # Development command
    command: python run_postgres_worker.py

  # MinIO local overrides
  minio:
    ports:
      - "9000:9000"
      - "9001:9001"
```

### 3. docker-compose.prod.yml (Production)

**Production-specific overrides**:

```yaml
version: '3.8'

services:
  postgres_worker:
    # Production settings
    restart: always

    # Production-optimized volumes (no source code mount)
    volumes:
      - /app/.venv

    # Override environment for production
    environment:
      - DB_HOST=${DB_HOST}  # Production PostgreSQL host
      - SCRAPER_HEADLESS=true
      - SCRAPER_DEBUG_HTML=false

    # Production command
    command: python run_postgres_worker.py

    # Resource limits (optional)
    deploy:
      resources:
        limits:
          cpus: '2'
          memory: 4G
        reservations:
          cpus: '1'
          memory: 2G

  # MinIO production settings
  minio:
    # Only expose to internal network
    ports:
      - "127.0.0.1:9000:9000"
      - "127.0.0.1:9001:9001"
```

### 4. .env.local.example

```bash
# Local Development Environment Configuration

# Environment identifier
DEPLOY_ENV=local

# Database (External PostgreSQL on host machine)
DB_HOST=host.docker.internal  # Docker Desktop: access host
# Or on Linux: Use IP of docker0 interface
# DB_HOST=172.17.0.1
DB_PORT=5432
DB_NAME=rightmove
DB_USER=postgres
DB_PASSWORD=your_local_password

# MinIO
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=minioadmin123
MINIO_ENDPOINT=minio:9000
MINIO_BUCKET_NAME=property-images
MINIO_SECURE=false
MINIO_PORT=9000
MINIO_CONSOLE_PORT=9001

# SMTP (Local testing - optional)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your.test@gmail.com
SMTP_PASSWORD=your_app_password
SMTP_FROM_EMAIL=your.test@gmail.com
SMTP_FROM_NAME=Rightmove Scraper (DEV)

# Application
TZ=Europe/London
SCRAPER_HEADLESS=false
SCRAPER_DEBUG_HTML=true
```

### 5. .env.prod.example

```bash
# Production Environment Configuration (IONOS VPS)

# Environment identifier
DEPLOY_ENV=prod

# Database (External PostgreSQL on VPS)
DB_HOST=localhost  # PostgreSQL on same VPS, outside Docker
DB_PORT=5432
DB_NAME=rightmove
DB_USER=postgres
DB_PASSWORD=CHANGE_THIS_SECURE_PASSWORD_123

# MinIO
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=CHANGE_THIS_MINIO_PASSWORD_456
MINIO_ENDPOINT=minio:9000
MINIO_BUCKET_NAME=property-images
MINIO_SECURE=false
MINIO_PORT=9000
MINIO_CONSOLE_PORT=9001

# SMTP (IONOS)
SMTP_HOST=smtp.ionos.co.uk
SMTP_PORT=587
SMTP_USER=noreply@yourdomain.com
SMTP_PASSWORD=your_ionos_password
SMTP_FROM_EMAIL=noreply@yourdomain.com
SMTP_FROM_NAME=Rightmove Property Alerts

# Application
TZ=Europe/London
SCRAPER_HEADLESS=true
SCRAPER_DEBUG_HTML=false
```

### 6. docker-compose.sh (Wrapper Script)

```bash
#!/bin/bash
# Auto-detect environment and run docker compose

set -e

# Detect environment based on which .env file exists
if [ -f ".env.local" ]; then
    echo "🔧 Using LOCAL environment"
    COMPOSE_FILES="-f docker-compose.yml -f docker-compose.local.yml"
    ENV_FILE=".env.local"
    ENV_NAME="local"
elif [ -f ".env.prod" ]; then
    echo "🚀 Using PRODUCTION environment"
    COMPOSE_FILES="-f docker-compose.yml -f docker-compose.prod.yml"
    ENV_FILE=".env.prod"
    ENV_NAME="prod"
else
    echo "❌ Error: No environment file found!"
    echo ""
    echo "Please create one of:"
    echo "  .env.local  - for local development"
    echo "  .env.prod   - for production"
    echo ""
    echo "Example files:"
    echo "  .env.local.example"
    echo "  .env.prod.example"
    exit 1
fi

# Show configuration
echo "Environment: $ENV_NAME"
echo "Compose files: $COMPOSE_FILES"
echo "Env file: $ENV_FILE"
echo ""

# Run docker compose with detected configuration
docker compose --env-file "$ENV_FILE" $COMPOSE_FILES "$@"
```

### 7. docker-compose.bat (Windows Wrapper)

```batch
@echo off
REM Auto-detect environment and run docker compose (Windows)

setlocal

REM Detect environment
if exist ".env.local" (
    echo [32m[*] Using LOCAL environment[0m
    set COMPOSE_FILES=-f docker-compose.yml -f docker-compose.local.yml
    set ENV_FILE=.env.local
    set ENV_NAME=local
) else if exist ".env.prod" (
    echo [33m[*] Using PRODUCTION environment[0m
    set COMPOSE_FILES=-f docker-compose.yml -f docker-compose.prod.yml
    set ENV_FILE=.env.prod
    set ENV_NAME=prod
) else (
    echo [31m[ERROR] No environment file found![0m
    echo.
    echo Please create one of:
    echo   .env.local  - for local development
    echo   .env.prod   - for production
    echo.
    echo Example files:
    echo   .env.local.example
    echo   .env.prod.example
    exit /b 1
)

echo Environment: %ENV_NAME%
echo Compose files: %COMPOSE_FILES%
echo Env file: %ENV_FILE%
echo.

REM Run docker compose
docker compose --env-file "%ENV_FILE%" %COMPOSE_FILES% %*

endlocal
```

---

## Environment Detection

### How It Works

1. **User creates environment file**:
   ```bash
   # Local development
   cp .env.local.example .env.local
   # Edit .env.local with local settings
   ```

2. **Wrapper script detects**:
   - Checks if `.env.local` exists → Use local config
   - Checks if `.env.prod` exists → Use production config
   - Neither exists → Show error

3. **Docker Compose loads**:
   - Base configuration from `docker-compose.yml`
   - Override configuration from environment-specific file
   - Environment variables from `.env.local` or `.env.prod`

### Example Usage

```bash
# Linux/Mac
./docker-compose.sh up -d
./docker-compose.sh logs -f postgres_worker
./docker-compose.sh down

# Windows
docker-compose.bat up -d
docker-compose.bat logs -f postgres_worker
docker-compose.bat down
```

---

## PostgreSQL Connection

### Local Development (Windows/Mac/Linux)

#### Option 1: Docker Desktop (Recommended)

**host.docker.internal** automatically resolves to host machine:

```bash
# .env.local
DB_HOST=host.docker.internal
```

#### Option 2: Linux (Docker Engine)

Need to find Docker bridge IP:

```bash
# Find Docker bridge IP
ip addr show docker0

# Usually: 172.17.0.1
DB_HOST=172.17.0.1
```

Or use host network mode:

```yaml
# docker-compose.local.yml
services:
  postgres_worker:
    network_mode: host
```

#### PostgreSQL Configuration (Local)

Allow connections from Docker:

**Edit postgresql.conf**:
```
listen_addresses = '*'
```

**Edit pg_hba.conf**:
```
# Allow Docker network
host    all    all    172.17.0.0/16    md5

# Or allow localhost
host    all    all    127.0.0.1/32     md5
```

Restart PostgreSQL:
```bash
# Windows
net stop postgresql-x64-15
net start postgresql-x64-15

# Linux
sudo systemctl restart postgresql

# Mac
brew services restart postgresql
```

### Production (IONOS VPS)

PostgreSQL installed on VPS, outside Docker:

```bash
# .env.prod
DB_HOST=localhost  # Same machine, outside Docker
```

**Docker network configuration**:

```yaml
# docker-compose.prod.yml
services:
  postgres_worker:
    network_mode: host  # Access localhost PostgreSQL
```

Or use bridge network with extra_hosts:

```yaml
services:
  postgres_worker:
    extra_hosts:
      - "postgres:host-gateway"  # postgres resolves to host
```

Then:
```bash
DB_HOST=postgres
```

---

## Migration Steps

### Step 1: Backup Current Setup

```bash
# Backup database
docker compose exec postgres pg_dump -U postgres rightmove > backup_before_migration.sql

# Backup .env
cp .env .env.backup

# Backup docker-compose.yml
cp docker-compose.yml docker-compose.yml.backup
```

### Step 2: Install PostgreSQL on Host

#### Windows

1. Download from: https://www.postgresql.org/download/windows/
2. Install PostgreSQL 15
3. Note password for `postgres` user
4. Default port: 5432

#### Linux (Ubuntu/IONOS VPS)

```bash
# Install PostgreSQL
sudo apt update
sudo apt install postgresql-15 postgresql-contrib-15 -y

# Start service
sudo systemctl start postgresql
sudo systemctl enable postgresql

# Set password
sudo -u postgres psql -c "ALTER USER postgres PASSWORD 'your_secure_password';"
```

#### Mac

```bash
# Install via Homebrew
brew install postgresql@15

# Start service
brew services start postgresql@15
```

### Step 3: Create Database on Host PostgreSQL

```bash
# Connect to PostgreSQL
psql -U postgres

# Create database
CREATE DATABASE rightmove;

# Exit
\q

# Restore backup (if migrating existing data)
psql -U postgres -d rightmove < backup_before_migration.sql
```

### Step 4: Create New Configuration Files

```bash
# Create environment-specific files
touch docker-compose.local.yml
touch docker-compose.prod.yml

# Create environment variable files
cp .env.local.example .env.local
# Edit .env.local with your local settings

# Create wrapper scripts
touch docker-compose.sh
chmod +x docker-compose.sh

# Windows
touch docker-compose.bat
```

Copy configurations from this proposal into each file.

### Step 5: Update .gitignore

```bash
# Add to .gitignore
echo "" >> .gitignore
echo "# Environment files" >> .gitignore
echo ".env.local" >> .gitignore
echo ".env.prod" >> .gitignore
```

### Step 6: Test Local Environment

```bash
# Linux/Mac
./docker-compose.sh up -d

# Windows
docker-compose.bat up -d

# Check logs
./docker-compose.sh logs -f postgres_worker

# Test database connection
./docker-compose.sh exec postgres_worker python -c "
import asyncio
import asyncpg
from db.config import DB_CONFIG

async def test():
    conn = await asyncpg.connect(**DB_CONFIG)
    result = await conn.fetchval('SELECT version()')
    print('✅ Connected:', result)
    await conn.close()

asyncio.run(test())
"
```

### Step 7: Test Production Environment (on VPS)

```bash
# On VPS
cd /opt/movepaser

# Create production environment
cp .env.prod.example .env.prod
nano .env.prod  # Edit with production settings

# Install PostgreSQL on VPS (if not already)
sudo apt install postgresql-15 -y

# Deploy
./docker-compose.sh up -d

# Check logs
./docker-compose.sh logs -f postgres_worker
```

### Step 8: Remove Old Docker PostgreSQL Service

Once confirmed working, remove PostgreSQL from docker-compose.yml:

```yaml
# DELETE this entire section from docker-compose.yml
# services:
#   postgres:
#     image: postgres:15
#     ...
```

Remove postgres volume:
```bash
docker volume rm movepaser_postgres_data
```

---

## Testing Strategy

### Test Checklist

#### Local Environment

- [ ] PostgreSQL running on host
- [ ] Docker containers start successfully
- [ ] Worker connects to host PostgreSQL
- [ ] Scraper runs without errors
- [ ] MinIO accessible
- [ ] Database queries work
- [ ] Geocoding worker runs
- [ ] Email sending works (if configured)

#### Production Environment

- [ ] PostgreSQL installed on VPS
- [ ] Docker containers start on VPS
- [ ] Worker connects to VPS PostgreSQL
- [ ] Scraper runs in headless mode
- [ ] Scheduled tasks work
- [ ] Backups created successfully
- [ ] Email notifications work

### Test Commands

```bash
# Test database connection
./docker-compose.sh exec postgres_worker python -c "
from db.database import DatabaseConnector
from db.config import DB_CONFIG
import asyncio

async def test():
    db = DatabaseConnector()
    await db.connect(**DB_CONFIG)
    print('✅ Database connected')
    count = await db.conn.fetchval('SELECT COUNT(*) FROM properties')
    print(f'Properties in database: {count}')
    await db.disconnect()

asyncio.run(test())
"

# Test scraper
./docker-compose.sh exec postgres_worker python -m scraper.run

# Test MinIO
curl http://localhost:9000/minio/health/live
```

---

## Rollback Plan

If migration fails, rollback to original setup:

```bash
# Stop new containers
./docker-compose.sh down

# Restore old configuration
cp docker-compose.yml.backup docker-compose.yml
cp .env.backup .env

# Start old setup
docker compose up -d

# Restore database (if needed)
docker compose exec postgres psql -U postgres -d rightmove < backup_before_migration.sql
```

---

## Benefits of This Approach

### Development Benefits

✅ **Easier debugging**
- PostgreSQL logs visible in host system
- Can use pgAdmin/DataGrip directly
- No Docker networking issues

✅ **Better performance**
- No Docker overhead for database
- Faster queries
- Direct disk I/O

✅ **Simpler backups**
- Standard PostgreSQL backup tools
- No volume management
- Easier to restore

### Production Benefits

✅ **Persistence**
- Database survives container restarts
- No data loss risk
- Standard PostgreSQL management

✅ **Performance**
- Native performance
- Better resource allocation
- Easier to scale

✅ **Maintainability**
- Standard PostgreSQL tools work
- Easier upgrades
- Better monitoring

### DevOps Benefits

✅ **Clear environments**
- Explicit local vs production
- No accidental production changes
- Environment-specific optimizations

✅ **Flexibility**
- Can change database settings independently
- Different PostgreSQL versions per environment
- Easy to test migrations

---

## Recommendations

1. **Use Approach 3** (Wrapper Script)
   - Best balance of simplicity and power
   - Automatic environment detection
   - Clean separation

2. **Keep PostgreSQL External**
   - Better performance
   - Easier management
   - Standard tooling

3. **Use .env files for configuration**
   - Don't commit to Git
   - Document in .example files
   - Validate on startup

4. **Test thoroughly before deployment**
   - Test local first
   - Test production on staging
   - Have rollback plan ready

---

## Next Steps

1. **Approve proposal**
2. **Create configuration files**
3. **Test on local machine**
4. **Deploy to VPS**
5. **Document any issues**
6. **Update deployment guide**

---

## Questions to Consider

1. Do you want automatic environment detection or explicit selection?
2. Should MinIO also run externally, or is Docker fine?
3. Do you need a staging environment (third environment)?
4. Should we version the compose files in Git?
5. Do you want database migration scripts auto-run?

---

## Conclusion

This proposal provides:
- ✅ Clean environment separation
- ✅ External PostgreSQL (better performance)
- ✅ Automatic environment detection
- ✅ Simple commands
- ✅ Easy rollback
- ✅ Production-ready

**Recommended**: Proceed with Approach 3 (Wrapper Script) implementation.
