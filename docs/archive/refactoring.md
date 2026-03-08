# Refactoring Plan: Best Practices Compliance

**Project**: Rightmove Property Scraper
**Date**: February 16, 2026
**Audit Findings**: 30 issues identified across 10 categories

## Executive Summary

This document outlines a phased approach to addressing code quality, security, and architecture issues identified in the codebase audit. Issues are organized by severity and include specific fixes with code examples.

**Severity Breakdown**:
- **CRITICAL** (3 issues): Security vulnerabilities requiring immediate attention
- **HIGH** (7 issues): Major quality/reliability issues that must be fixed before production
- **MEDIUM** (12 issues): Important improvements for robustness and maintainability
- **LOW** (8 issues): Code quality enhancements for long-term maintainability

**Implementation Timeline**:
- **Phase 1 (Immediate)**: Critical security fixes - 1-2 days
- **Phase 2 (Short-term)**: High priority fixes - 1-2 weeks
- **Phase 3 (Medium-term)**: Medium priority improvements - 2-4 weeks
- **Phase 4 (Long-term)**: Low priority enhancements - ongoing

---

## Phase 1: CRITICAL Security Fixes (Immediate)

### 1.1 Remove Hardcoded Database Credentials

**Location**: `db/database.py:16`
**Severity**: CRITICAL
**Risk**: Database password exposed in source code

**Current Code**:
```python
DB_CONFIG = {
    'host': 'localhost',
    'port': 5432,
    'database': 'move',
    'user': 'postgres',
    'password': 'postgres'  # HARDCODED PASSWORD
}
```

**Fix**:
```python
import os
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    'host': os.getenv('DB_HOST', 'localhost'),
    'port': int(os.getenv('DB_PORT', '5432')),
    'database': os.getenv('DB_NAME', 'move'),
    'user': os.getenv('DB_USER', 'postgres'),
    'password': os.getenv('DB_PASSWORD')  # From environment
}

# Validate required fields
if not DB_CONFIG['password']:
    raise ValueError("DB_PASSWORD environment variable is required")
```

**Create `.env` file** (add to .gitignore):
```env
DB_HOST=localhost
DB_PORT=5432
DB_NAME=move
DB_USER=postgres
DB_PASSWORD=your_secure_password_here
```

**Update `.gitignore`**:
```
.env
.env.local
.env.*.local
```

**Also Fix**: `db/config.py` has same issue

---

### 1.2 Remove Default MinIO Credentials

**Location**: `workers/minio_config.py:10-11`
**Severity**: CRITICAL
**Risk**: Storage system accessible with default credentials

**Current Code**:
```python
MINIO_CONFIG = {
    'endpoint': 'localhost:9000',
    'access_key': 'minioadmin',  # DEFAULT CREDENTIALS
    'secret_key': 'minioadmin',
    'secure': False
}
```

**Fix**:
```python
import os
from dotenv import load_dotenv

load_dotenv()

MINIO_CONFIG = {
    'endpoint': os.getenv('MINIO_ENDPOINT', 'localhost:9000'),
    'access_key': os.getenv('MINIO_ACCESS_KEY'),
    'secret_key': os.getenv('MINIO_SECRET_KEY'),
    'secure': os.getenv('MINIO_SECURE', 'false').lower() == 'true',
    'bucket_name': os.getenv('MINIO_BUCKET', 'property-images')
}

# Validate required fields
if not MINIO_CONFIG['access_key'] or not MINIO_CONFIG['secret_key']:
    raise ValueError("MINIO_ACCESS_KEY and MINIO_SECRET_KEY are required")
```

**Update `.env`**:
```env
MINIO_ENDPOINT=localhost:9000
MINIO_ACCESS_KEY=your_secure_access_key
MINIO_SECRET_KEY=your_secure_secret_key
MINIO_SECURE=false
MINIO_BUCKET=property-images
```

---

### 1.3 Enable SSL for Database Connections

**Location**: `db/database.py:27`
**Severity**: CRITICAL
**Risk**: Unencrypted database traffic

**Current Code**:
```python
conn = await asyncpg.connect(**DB_CONFIG)
# No SSL configuration
```

**Fix**:
```python
import ssl

# Create SSL context
ssl_context = None
if os.getenv('DB_SSL_ENABLED', 'true').lower() == 'true':
    ssl_context = ssl.create_default_context()
    # For self-signed certificates in development
    if os.getenv('DB_SSL_VERIFY', 'true').lower() == 'false':
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE

# Update DB_CONFIG
DB_CONFIG = {
    'host': os.getenv('DB_HOST', 'localhost'),
    'port': int(os.getenv('DB_PORT', '5432')),
    'database': os.getenv('DB_NAME', 'move'),
    'user': os.getenv('DB_USER', 'postgres'),
    'password': os.getenv('DB_PASSWORD'),
    'ssl': ssl_context
}

# Connection
conn = await asyncpg.connect(**DB_CONFIG)
```

**Update `.env`**:
```env
DB_SSL_ENABLED=true
DB_SSL_VERIFY=true  # Set to false only in development
```

**Production Setup**: Obtain proper SSL certificates for PostgreSQL server

---

## Phase 2: HIGH Priority Fixes (1-2 weeks)

### 2.1 Replace Bare Except Clauses

**Location**: `scraper/property_parser.py` (15+ occurrences)
**Severity**: HIGH
**Risk**: Silent failures, difficult debugging, catches KeyboardInterrupt

**Current Code** (Example from property_parser.py):
```python
try:
    price = parse_price(price_text)
except:  # BARE EXCEPT
    price = None
```

**Fix**:
```python
import logging

logger = logging.getLogger(__name__)

try:
    price = parse_price(price_text)
except (ValueError, AttributeError, TypeError) as e:
    logger.warning(f"Failed to parse price '{price_text}': {e}")
    price = None
except Exception as e:
    logger.error(f"Unexpected error parsing price '{price_text}': {e}", exc_info=True)
    price = None
```

**Files to Fix**:
- `scraper/property_parser.py` (15+ occurrences)
- `scraper/run.py` (5+ occurrences)
- `workers/geocoding.py` (3 occurrences)
- `workers/image_tasks.py` (2 occurrences)

**Search and Replace Pattern**:
1. Search: `except:\s*\n`
2. Identify appropriate exception types
3. Add logging
4. Replace with specific exception handling

---

### 2.2 Fix Async Event Loop Issues

**Location**: `workers/email_tasks.py:333-340`
**Severity**: HIGH
**Risk**: RuntimeError in production, event loop conflicts

**Current Code**:
```python
def send_email_notification():
    """Send email notification - synchronous wrapper"""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.run_until_complete(_send_email_async())
```

**Fix** (since we removed Celery, this should be fully async):
```python
# Remove synchronous wrapper entirely

# In workers/task_handlers.py
async def email_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """Email notification task handler"""
    from workers.email_tasks import send_email_notification

    # Call async function directly
    result = await send_email_notification()

    if task_id:
        from workers.scheduler import handle_task_completion
        await handle_task_completion(task_id)

    return result

# In workers/email_tasks.py - rename _send_email_async to send_email_notification
async def send_email_notification() -> Dict[str, Any]:
    """Send email notification for new properties"""
    logger.info("Starting email notification task")
    # ... existing async code ...
```

**Also Fix**: Any other sync/async boundary issues

---

### 2.3 Implement Comprehensive Logging

**Location**: Throughout codebase (288 print() statements)
**Severity**: HIGH
**Risk**: No production debugging, no audit trail

**Create `utils/logging_config.py`**:
```python
import logging
import logging.handlers
import os
from pathlib import Path

def setup_logging():
    """Configure application-wide logging"""
    log_dir = Path('logs')
    log_dir.mkdir(exist_ok=True)

    log_level = os.getenv('LOG_LEVEL', 'INFO')

    # Root logger configuration
    logging.basicConfig(
        level=getattr(logging, log_level),
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            # Console handler
            logging.StreamHandler(),
            # File handler with rotation
            logging.handlers.RotatingFileHandler(
                log_dir / 'app.log',
                maxBytes=10*1024*1024,  # 10MB
                backupCount=5
            )
        ]
    )

    # Separate error log
    error_handler = logging.handlers.RotatingFileHandler(
        log_dir / 'errors.log',
        maxBytes=10*1024*1024,
        backupCount=5
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(
        logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    )
    logging.getLogger().addHandler(error_handler)

    # Suppress noisy third-party loggers
    logging.getLogger('asyncpg').setLevel(logging.WARNING)
    logging.getLogger('urllib3').setLevel(logging.WARNING)
```

**Update all modules**:
```python
# At top of each file
import logging
logger = logging.getLogger(__name__)

# Replace print() statements
# Before: print(f"Processing property {property_id}")
# After:  logger.info(f"Processing property {property_id}")

# Before: print(f"Error: {e}")
# After:  logger.error(f"Error processing: {e}", exc_info=True)
```

**Main entry points** (run_postgres_worker.py, scraper/run.py, etc.):
```python
from utils.logging_config import setup_logging

if __name__ == '__main__':
    setup_logging()
    # ... rest of code
```

---

### 2.4 Implement Input Validation

**Location**: All API/external data entry points
**Severity**: HIGH
**Risk**: Invalid data causing crashes, SQL injection potential

**Create `utils/validators.py`**:
```python
from typing import Any, Optional
import re
from datetime import datetime

class ValidationError(Exception):
    """Raised when validation fails"""
    pass

def validate_property_id(property_id: Any) -> int:
    """Validate Rightmove property ID"""
    try:
        pid = int(property_id)
        if pid <= 0 or pid > 999999999:
            raise ValidationError(f"Property ID out of range: {pid}")
        return pid
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid property ID: {property_id}")

def validate_price(price: Any) -> Optional[int]:
    """Validate property price"""
    if price is None:
        return None
    try:
        price_int = int(price)
        if price_int < 0 or price_int > 100_000_000:
            raise ValidationError(f"Price out of range: {price_int}")
        return price_int
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid price: {price}")

def validate_bedrooms(bedrooms: Any) -> Optional[int]:
    """Validate bedroom count"""
    if bedrooms is None:
        return None
    try:
        bed_int = int(bedrooms)
        if bed_int < 0 or bed_int > 50:
            raise ValidationError(f"Bedrooms out of range: {bed_int}")
        return bed_int
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid bedrooms: {bedrooms}")

def validate_url(url: str) -> str:
    """Validate URL format"""
    url_pattern = re.compile(
        r'^https?://'  # http:// or https://
        r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,6}\.?|'  # domain
        r'localhost|'  # localhost
        r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'  # or IP
        r'(?::\d+)?'  # optional port
        r'(?:/?|[/?]\S+)$', re.IGNORECASE
    )
    if not url_pattern.match(url):
        raise ValidationError(f"Invalid URL: {url}")
    return url

def sanitize_description(description: str, max_length: int = 10000) -> str:
    """Sanitize property description"""
    if not isinstance(description, str):
        return ""
    # Remove null bytes
    sanitized = description.replace('\x00', '')
    # Limit length
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length]
    return sanitized.strip()
```

**Use in property_parser.py**:
```python
from utils.validators import (
    validate_property_id, validate_price, validate_bedrooms,
    validate_url, sanitize_description, ValidationError
)

def parse_property(html: str, url: str) -> Dict[str, Any]:
    """Parse property from HTML"""
    logger.info(f"Parsing property from {url}")

    try:
        # Validate URL first
        url = validate_url(url)

        # Extract property ID
        property_id_raw = extract_property_id(html)
        property_id = validate_property_id(property_id_raw)

        # Extract and validate price
        price_raw = extract_price(html)
        price = validate_price(price_raw)

        # Extract and validate bedrooms
        bedrooms_raw = extract_bedrooms(html)
        bedrooms = validate_bedrooms(bedrooms_raw)

        # Sanitize description
        description_raw = extract_description(html)
        description = sanitize_description(description_raw)

        return {
            'property_id': property_id,
            'url': url,
            'price': price,
            'bedrooms': bedrooms,
            'description': description,
            # ... other fields
        }
    except ValidationError as e:
        logger.error(f"Validation failed for {url}: {e}")
        raise
    except Exception as e:
        logger.error(f"Failed to parse property from {url}: {e}", exc_info=True)
        raise
```

---

### 2.5 Implement Test Suite

**Location**: No tests currently exist
**Severity**: HIGH
**Risk**: No regression detection, difficult refactoring

**Create test structure**:
```
tests/
├── __init__.py
├── conftest.py              # Pytest fixtures
├── test_property_parser.py  # Parser tests
├── test_database.py         # Database tests
├── test_validators.py       # Validation tests
├── test_task_handlers.py    # Task handler tests
└── test_scheduler.py        # Scheduler tests
```

**Create `tests/conftest.py`**:
```python
import pytest
import asyncpg
import asyncio
from pathlib import Path

@pytest.fixture(scope='session')
def event_loop():
    """Create event loop for async tests"""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()

@pytest.fixture
async def db_connection():
    """Provide test database connection"""
    conn = await asyncpg.connect(
        host='localhost',
        port=5432,
        database='move_test',  # Separate test database
        user='postgres',
        password='postgres'
    )
    yield conn
    await conn.close()

@pytest.fixture
async def clean_database(db_connection):
    """Clean database before each test"""
    await db_connection.execute("TRUNCATE properties, addresses, task_queue CASCADE")
    yield
    await db_connection.execute("TRUNCATE properties, addresses, task_queue CASCADE")

@pytest.fixture
def sample_html():
    """Load sample HTML for parser tests"""
    html_path = Path('tests/fixtures/sample_property.html')
    return html_path.read_text(encoding='utf-8')
```

**Create `tests/test_validators.py`**:
```python
import pytest
from utils.validators import (
    validate_property_id, validate_price, validate_bedrooms,
    validate_url, sanitize_description, ValidationError
)

class TestPropertyIdValidation:
    def test_valid_property_id(self):
        assert validate_property_id(12345) == 12345
        assert validate_property_id("67890") == 67890

    def test_invalid_property_id(self):
        with pytest.raises(ValidationError):
            validate_property_id("invalid")
        with pytest.raises(ValidationError):
            validate_property_id(-1)
        with pytest.raises(ValidationError):
            validate_property_id(0)
        with pytest.raises(ValidationError):
            validate_property_id(1_000_000_000)

class TestPriceValidation:
    def test_valid_price(self):
        assert validate_price(350000) == 350000
        assert validate_price("450000") == 450000
        assert validate_price(None) is None

    def test_invalid_price(self):
        with pytest.raises(ValidationError):
            validate_price("invalid")
        with pytest.raises(ValidationError):
            validate_price(-1000)
        with pytest.raises(ValidationError):
            validate_price(200_000_000)

class TestDescriptionSanitization:
    def test_sanitize_normal_description(self):
        desc = "Beautiful 3 bed house"
        assert sanitize_description(desc) == desc

    def test_sanitize_with_null_bytes(self):
        desc = "House\x00with\x00nulls"
        assert sanitize_description(desc) == "Housewithnulls"

    def test_sanitize_too_long(self):
        desc = "A" * 15000
        sanitized = sanitize_description(desc, max_length=10000)
        assert len(sanitized) == 10000
```

**Create `tests/test_property_parser.py`**:
```python
import pytest
from scraper.property_parser import parse_property, extract_property_id

class TestPropertyParser:
    def test_extract_property_id(self, sample_html):
        property_id = extract_property_id(sample_html)
        assert property_id == 172094288

    def test_parse_complete_property(self, sample_html):
        url = "https://www.rightmove.co.uk/properties/172094288"
        property_data = parse_property(sample_html, url)

        assert property_data['property_id'] == 172094288
        assert property_data['price'] == 375000
        assert property_data['bedrooms'] == 3
        assert 'description' in property_data
        assert len(property_data['description']) > 0
```

**Update `requirements.txt`**:
```
pytest==7.4.3
pytest-asyncio==0.21.1
pytest-cov==4.1.0
```

**Create `pytest.ini`**:
```ini
[pytest]
asyncio_mode = auto
testpaths = tests
python_files = test_*.py
python_classes = Test*
python_functions = test_*
addopts =
    --verbose
    --cov=.
    --cov-report=html
    --cov-report=term-missing
```

**Run tests**:
```bash
pytest                    # Run all tests
pytest --cov             # With coverage
pytest -v -s             # Verbose with output
```

---

### 2.6 Fix Race Condition Handling

**Location**: `workers/postgres_worker.py:45`
**Severity**: HIGH
**Risk**: Masked race conditions, silent failures

**Current Code**:
```python
try:
    task = await self._claim_task(conn)
except Exception as e:
    # Generic exception might hide race conditions
    continue
```

**Fix**:
```python
import asyncpg.exceptions

try:
    task = await self._claim_task(conn)
    if task is None:
        # No tasks available - expected condition
        await asyncio.sleep(self.poll_interval)
        continue
except asyncpg.exceptions.UniqueViolationError as e:
    # Race condition: another worker claimed this task
    logger.debug(f"Task already claimed by another worker: {e}")
    continue
except asyncpg.exceptions.DeadlockDetectedError as e:
    # Database deadlock - retry after brief delay
    logger.warning(f"Deadlock detected while claiming task: {e}")
    await asyncio.sleep(0.1)
    continue
except asyncpg.exceptions.PostgresError as e:
    # Other database errors
    logger.error(f"Database error claiming task: {e}", exc_info=True)
    await asyncio.sleep(1)
    continue
except Exception as e:
    # Unexpected errors
    logger.error(f"Unexpected error claiming task: {e}", exc_info=True)
    await asyncio.sleep(1)
    continue
```

---

### 2.7 Fix SQL Result Parsing

**Location**: `workers/image_tasks.py:140`
**Severity**: HIGH
**Risk**: Crashes when query result format changes

**Current Code**:
```python
# Assumes specific result format
result = await conn.fetch("SELECT ...")
property_id = result[0][0]  # Fragile indexing
```

**Fix**:
```python
# Use named access
result = await conn.fetchrow("SELECT property_id, url FROM properties WHERE ...")
if not result:
    logger.warning("No property found")
    return None

property_id = result['property_id']
url = result['url']

# Or with fetchval for single value
property_id = await conn.fetchval(
    "SELECT property_id FROM properties WHERE id = $1",
    id
)
if property_id is None:
    logger.warning(f"Property not found with id={id}")
    return None
```

**Apply to all SQL queries in**:
- `workers/image_tasks.py`
- `workers/geocoding.py`
- `workers/email_tasks.py`
- `scraper/run.py`

---

## Phase 3: MEDIUM Priority Improvements (2-4 weeks)

### 3.1 Implement Connection Pooling

**Location**: Multiple files create individual connections
**Severity**: MEDIUM
**Impact**: Resource exhaustion under load

**Create `db/connection_pool.py`**:
```python
import asyncpg
from typing import Optional
import logging

logger = logging.getLogger(__name__)

class DatabasePool:
    """Singleton database connection pool"""
    _instance: Optional['DatabasePool'] = None
    _pool: Optional[asyncpg.Pool] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    async def initialize(self, db_config: dict, min_size: int = 5, max_size: int = 20):
        """Initialize connection pool"""
        if self._pool is not None:
            logger.warning("Pool already initialized")
            return

        self._pool = await asyncpg.create_pool(
            **db_config,
            min_size=min_size,
            max_size=max_size,
            command_timeout=60,
            max_queries=50000,
            max_inactive_connection_lifetime=300
        )
        logger.info(f"Database pool initialized (min={min_size}, max={max_size})")

    async def close(self):
        """Close connection pool"""
        if self._pool:
            await self._pool.close()
            self._pool = None
            logger.info("Database pool closed")

    def acquire(self):
        """Acquire connection from pool"""
        if not self._pool:
            raise RuntimeError("Pool not initialized")
        return self._pool.acquire()

    @property
    def pool(self) -> asyncpg.Pool:
        """Get pool instance"""
        if not self._pool:
            raise RuntimeError("Pool not initialized")
        return self._pool

# Global pool instance
db_pool = DatabasePool()
```

**Use in workers**:
```python
from db.connection_pool import db_pool

async def main():
    # Initialize pool once at startup
    await db_pool.initialize(DB_CONFIG, min_size=5, max_size=20)

    try:
        # Use pool in workers
        worker = PostgresWorker(pool=db_pool.pool)
        await worker.start()
    finally:
        await db_pool.close()

# In task handlers
async def scraper_handler(payload: dict, task_id: int = None):
    async with db_pool.acquire() as conn:
        # Use connection
        await conn.execute("...")
```

---

### 3.2 Add Request Timeouts

**Location**: `scraper/run.py` (browser requests)
**Severity**: MEDIUM
**Impact**: Hanging requests, resource exhaustion

**Current Code**:
```python
# No timeout specified
page = await browser.new_page()
await page.goto(url)
```

**Fix**:
```python
import asyncio

# Configure timeouts
PAGE_TIMEOUT = 30000  # 30 seconds
NAVIGATION_TIMEOUT = 60000  # 60 seconds

page = await browser.new_page()
page.set_default_timeout(PAGE_TIMEOUT)
page.set_default_navigation_timeout(NAVIGATION_TIMEOUT)

try:
    # Also use asyncio.wait_for for additional safety
    await asyncio.wait_for(
        page.goto(url, wait_until='networkidle'),
        timeout=NAVIGATION_TIMEOUT / 1000
    )
except asyncio.TimeoutError:
    logger.error(f"Timeout loading page: {url}")
    raise
```

---

### 3.3 Implement Rate Limiting

**Location**: `scraper/run.py`
**Severity**: MEDIUM
**Impact**: IP bans, service disruptions

**Create `utils/rate_limiter.py`**:
```python
import asyncio
import time
from collections import deque
from typing import Optional

class RateLimiter:
    """Token bucket rate limiter"""

    def __init__(self, max_requests: int, time_window: float):
        """
        Args:
            max_requests: Maximum requests allowed in time window
            time_window: Time window in seconds
        """
        self.max_requests = max_requests
        self.time_window = time_window
        self.requests = deque()
        self._lock = asyncio.Lock()

    async def acquire(self):
        """Wait until request is allowed"""
        async with self._lock:
            now = time.time()

            # Remove old requests outside time window
            while self.requests and self.requests[0] < now - self.time_window:
                self.requests.popleft()

            # Check if we need to wait
            if len(self.requests) >= self.max_requests:
                sleep_time = self.requests[0] + self.time_window - now
                if sleep_time > 0:
                    await asyncio.sleep(sleep_time)
                    # Remove expired request
                    self.requests.popleft()

            # Record this request
            self.requests.append(time.time())
```

**Use in scraper**:
```python
from utils.rate_limiter import RateLimiter

# Limit to 10 requests per minute
rate_limiter = RateLimiter(max_requests=10, time_window=60)

async def scrape_property(url: str):
    # Wait for rate limit
    await rate_limiter.acquire()

    # Now scrape
    async with page:
        await page.goto(url)
        # ...
```

---

### 3.4 Add JSONB Validation for Task Payloads

**Location**: Task queue operations
**Severity**: MEDIUM
**Impact**: Invalid payloads cause task failures

**Create `utils/payload_schemas.py`**:
```python
from typing import Any, Dict
import jsonschema

# Define schemas for each task type
SCRAPER_PAYLOAD_SCHEMA = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "format": "uri"},
        "force_refresh": {"type": "boolean"}
    },
    "additionalProperties": False
}

GEOCODING_PAYLOAD_SCHEMA = {
    "type": "object",
    "properties": {
        "property_id": {"type": "integer", "minimum": 1},
        "address": {"type": "string"}
    },
    "additionalProperties": False
}

EMAIL_PAYLOAD_SCHEMA = {
    "type": "object",
    "properties": {
        "recipient": {"type": "string", "format": "email"},
        "cutoff_hours": {"type": "integer", "minimum": 1}
    },
    "additionalProperties": False
}

SCHEMAS = {
    'scraper': SCRAPER_PAYLOAD_SCHEMA,
    'geocoding': GEOCODING_PAYLOAD_SCHEMA,
    'email': EMAIL_PAYLOAD_SCHEMA
}

def validate_task_payload(task_type: str, payload: Dict[str, Any]) -> None:
    """Validate task payload against schema"""
    schema = SCHEMAS.get(task_type)
    if not schema:
        raise ValueError(f"Unknown task type: {task_type}")

    try:
        jsonschema.validate(instance=payload, schema=schema)
    except jsonschema.ValidationError as e:
        raise ValueError(f"Invalid payload for {task_type}: {e.message}")
```

**Use when enqueuing tasks**:
```python
from utils.payload_schemas import validate_task_payload

async def enqueue_task(task_type: str, payload: dict):
    # Validate before inserting
    validate_task_payload(task_type, payload)

    await conn.execute("""
        INSERT INTO task_queue (task_type, task_payload)
        VALUES ($1, $2)
    """, task_type, payload)
```

---

### 3.5 Add Monitoring and Metrics

**Severity**: MEDIUM
**Impact**: No visibility into system health

**Create `utils/metrics.py`**:
```python
from dataclasses import dataclass
from typing import Dict
import time
import asyncio

@dataclass
class Metrics:
    """Application metrics"""
    tasks_processed: int = 0
    tasks_failed: int = 0
    tasks_retried: int = 0
    properties_scraped: int = 0
    geocoding_success: int = 0
    geocoding_failed: int = 0
    emails_sent: int = 0

    def to_dict(self) -> Dict[str, int]:
        return {
            'tasks_processed': self.tasks_processed,
            'tasks_failed': self.tasks_failed,
            'tasks_retried': self.tasks_retried,
            'properties_scraped': self.properties_scraped,
            'geocoding_success': self.geocoding_success,
            'geocoding_failed': self.geocoding_failed,
            'emails_sent': self.emails_sent
        }

# Global metrics instance
metrics = Metrics()

async def metrics_reporter():
    """Periodically log metrics"""
    while True:
        await asyncio.sleep(300)  # Every 5 minutes
        logger.info(f"Metrics: {metrics.to_dict()}")
```

**Use in handlers**:
```python
from utils.metrics import metrics

async def scraper_handler(payload: dict, task_id: int = None):
    try:
        result = await scraper_main()
        metrics.properties_scraped += result.get('count', 0)
        return result
    except Exception as e:
        metrics.tasks_failed += 1
        raise
```

---

### 3.6 Improve Error Context

**Severity**: MEDIUM
**Impact**: Difficult debugging

**Pattern to apply**:
```python
# Before
try:
    result = process_data(data)
except Exception as e:
    logger.error(f"Error: {e}")

# After
try:
    result = process_data(data)
except Exception as e:
    logger.error(
        f"Failed to process data",
        extra={
            'error': str(e),
            'data_type': type(data).__name__,
            'data_length': len(data) if hasattr(data, '__len__') else None
        },
        exc_info=True
    )
```

---

### 3.7 Add Database Migration Versioning

**Location**: `db/` directory
**Severity**: MEDIUM
**Impact**: Difficult to track schema changes

**Create `db/migrations/` structure**:
```
db/
└── migrations/
    ├── 001_initial_schema.sql
    ├── 002_add_snapshots.sql
    ├── 003_add_queue.sql
    ├── 004_add_scheduler.sql
    └── versions.txt
```

**Create `db/migrate.py`**:
```python
import asyncpg
from pathlib import Path
import logging

logger = logging.getLogger(__name__)

async def get_current_version(conn) -> int:
    """Get current schema version"""
    try:
        version = await conn.fetchval("""
            SELECT version FROM schema_version ORDER BY applied_at DESC LIMIT 1
        """)
        return version or 0
    except asyncpg.UndefinedTableError:
        # Table doesn't exist yet
        await conn.execute("""
            CREATE TABLE schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMPTZ DEFAULT NOW(),
                description TEXT
            )
        """)
        return 0

async def apply_migration(conn, version: int, sql_file: Path):
    """Apply a migration"""
    logger.info(f"Applying migration {version}: {sql_file.name}")

    sql = sql_file.read_text()

    async with conn.transaction():
        await conn.execute(sql)
        await conn.execute("""
            INSERT INTO schema_version (version, description)
            VALUES ($1, $2)
        """, version, sql_file.stem)

    logger.info(f"Migration {version} applied successfully")

async def migrate():
    """Apply all pending migrations"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        current_version = await get_current_version(conn)
        migrations_dir = Path('db/migrations')

        migration_files = sorted(migrations_dir.glob('*.sql'))

        for migration_file in migration_files:
            # Extract version from filename (e.g., "001_initial.sql" -> 1)
            version = int(migration_file.stem.split('_')[0])

            if version > current_version:
                await apply_migration(conn, version, migration_file)

        logger.info("All migrations applied")
    finally:
        await conn.close()
```

---

### 3.8-3.12 Additional Medium Priority Items

**3.8 Health Check Endpoints**: Add `/health` endpoint for monitoring
**3.9 Graceful Degradation**: Handle missing optional data gracefully
**3.10 Configuration Validation**: Validate all config on startup
**3.11 Idempotency Checks**: Ensure tasks can be safely retried
**3.12 Structured Exception Hierarchy**: Custom exception types

---

## Phase 4: LOW Priority Enhancements (Ongoing)

### 4.1 Add Type Hints Throughout

**Location**: Most functions lack type hints
**Severity**: LOW
**Impact**: Reduced IDE support, harder maintenance

**Example improvements**:
```python
# Before
def parse_price(price_text):
    return int(price_text.replace('£', '').replace(',', ''))

# After
from typing import Optional

def parse_price(price_text: str) -> Optional[int]:
    """Parse price from text like '£350,000'

    Args:
        price_text: Raw price string from webpage

    Returns:
        Price as integer, or None if invalid
    """
    try:
        return int(price_text.replace('£', '').replace(',', ''))
    except (ValueError, AttributeError):
        return None
```

**Run type checker**:
```bash
pip install mypy
mypy scraper/ workers/ db/
```

**Create `mypy.ini`**:
```ini
[mypy]
python_version = 3.11
warn_return_any = True
warn_unused_configs = True
disallow_untyped_defs = True
```

---

### 4.2 Improve Documentation

**Severity**: LOW
**Impact**: Harder onboarding

**Add docstrings to all modules**:
```python
"""
scraper.property_parser
~~~~~~~~~~~~~~~~~~~~~~~

Parses Rightmove property HTML pages into structured data.

This module handles:
- Property ID extraction
- Price parsing
- Property type identification
- Description extraction
- Image URL collection

Example:
    >>> html = fetch_property_html(url)
    >>> data = parse_property(html, url)
    >>> print(data['property_id'])
    172094288
"""
```

**Add README to each package**:
- `scraper/README.md`
- `workers/README.md`
- `db/README.md`
- `utils/README.md`

---

### 4.3 Extract Magic Numbers

**Severity**: LOW
**Impact**: Unclear configuration

**Create `config/constants.py`**:
```python
# Scraper settings
SCRAPER_PAGE_TIMEOUT = 30000  # ms
SCRAPER_NAVIGATION_TIMEOUT = 60000  # ms
SCRAPER_MAX_RETRIES = 3
SCRAPER_RETRY_DELAY = 5  # seconds

# Rate limiting
RATE_LIMIT_REQUESTS = 10
RATE_LIMIT_WINDOW = 60  # seconds

# Task queue
TASK_MAX_RETRIES = 3
TASK_RETRY_DELAY = 60  # seconds
WORKER_POLL_INTERVAL = 5  # seconds

# Scheduler
SCHEDULER_CHECK_INTERVAL = 60  # seconds

# Email
EMAIL_CUTOFF_HOURS = 24
EMAIL_DESCRIPTION_MAX_LENGTH = 500

# Database
DB_POOL_MIN_SIZE = 5
DB_POOL_MAX_SIZE = 20
DB_CONNECTION_TIMEOUT = 60
```

**Use throughout codebase**:
```python
from config.constants import SCRAPER_PAGE_TIMEOUT

page.set_default_timeout(SCRAPER_PAGE_TIMEOUT)
```

---

### 4.4-4.8 Additional Low Priority Items

**4.4 Code Duplication**: Extract common patterns
**4.5 Naming Conventions**: Consistent naming
**4.6 File Organization**: Group related modules
**4.7 Dependency Pinning**: Pin all versions in requirements.txt
**4.8 CI/CD Pipeline**: GitHub Actions for tests

---

## Implementation Checklist

### Phase 1: Critical Security (Days 1-2)
- [ ] Move DB password to environment variables
- [ ] Move MinIO credentials to environment variables
- [ ] Enable SSL for database connections
- [ ] Create `.env` file and update `.gitignore`
- [ ] Test all connections with new configuration
- [ ] Update deployment documentation

### Phase 2: High Priority (Weeks 1-2)
- [ ] Replace all bare except clauses (15+ occurrences)
- [ ] Fix async event loop issues in email_tasks.py
- [ ] Implement logging framework (utils/logging_config.py)
- [ ] Replace all 288 print() statements with logger calls
- [ ] Create validators.py with input validation
- [ ] Add validation to property_parser.py
- [ ] Set up pytest and test structure
- [ ] Write tests for validators (80%+ coverage)
- [ ] Write tests for property_parser (80%+ coverage)
- [ ] Fix race condition handling in postgres_worker.py
- [ ] Fix SQL result parsing in image_tasks.py
- [ ] Run full test suite and fix failures

### Phase 3: Medium Priority (Weeks 3-4)
- [ ] Implement connection pooling (db/connection_pool.py)
- [ ] Update all workers to use connection pool
- [ ] Add timeouts to all browser operations
- [ ] Implement rate limiter (utils/rate_limiter.py)
- [ ] Add JSONB payload validation
- [ ] Implement metrics collection
- [ ] Add metrics reporter
- [ ] Improve error context in logging
- [ ] Create database migration system
- [ ] Migrate existing migrations to versioned system
- [ ] Add health check endpoint
- [ ] Add configuration validation

### Phase 4: Low Priority (Ongoing)
- [ ] Add type hints to all functions
- [ ] Configure mypy and fix type errors
- [ ] Write module docstrings
- [ ] Create package READMEs
- [ ] Extract magic numbers to constants
- [ ] Reduce code duplication
- [ ] Set up CI/CD pipeline
- [ ] Pin all dependency versions

---

## Testing Strategy

**Per Phase Testing**:
1. **Phase 1**: Manual testing of all connections, verify environment variables work
2. **Phase 2**: Automated test suite with 80%+ coverage on critical paths
3. **Phase 3**: Load testing for connection pooling, integration tests
4. **Phase 4**: Type checking, documentation review

**Testing Commands**:
```bash
# Run all tests
pytest

# Run with coverage
pytest --cov --cov-report=html

# Run specific test file
pytest tests/test_validators.py -v

# Run type checking
mypy scraper/ workers/ db/

# Load testing (after Phase 3)
locust -f tests/load_test.py
```

---

## Deployment Plan

**Phase 1 Deployment** (Critical - do first):
1. Create `.env` file on production server
2. Set all environment variables
3. Test database connection
4. Test MinIO connection
5. Deploy updated code
6. Monitor logs for connection issues

**Phase 2 Deployment** (After testing):
1. Deploy logging configuration
2. Deploy validation code
3. Deploy test suite
4. Run tests on staging
5. Deploy to production
6. Monitor error logs

**Phase 3 Deployment** (Incremental):
1. Deploy connection pooling
2. Monitor connection metrics
3. Deploy rate limiting
4. Monitor request rates
5. Deploy remaining improvements

**Phase 4 Deployment** (Ongoing):
- Deploy as features are completed
- No critical dependencies

---

## Success Metrics

**Phase 1 Success**:
- [ ] Zero hardcoded credentials in codebase
- [ ] All connections use SSL
- [ ] Environment variables validated on startup

**Phase 2 Success**:
- [ ] Zero bare except clauses
- [ ] 80%+ test coverage on critical paths
- [ ] Zero print() statements (all logging)
- [ ] All inputs validated

**Phase 3 Success**:
- [ ] Connection pool utilization < 80%
- [ ] Zero timeout errors under normal load
- [ ] All task payloads validated

**Phase 4 Success**:
- [ ] Mypy passes with no errors
- [ ] 100% of functions have docstrings
- [ ] CI/CD pipeline green

---

## Risk Assessment

**High Risk Changes**:
- Database connection SSL (could break existing connections)
- Async event loop changes (could affect task execution)
- Connection pooling (could affect performance)

**Mitigation**:
- Test on staging first
- Deploy during low-traffic periods
- Have rollback plan ready
- Monitor metrics closely after deployment

**Low Risk Changes**:
- Adding logging
- Adding tests
- Adding type hints
- Documentation

---

## Estimated Effort

**Phase 1**: 1-2 days (1 developer)
**Phase 2**: 1-2 weeks (1-2 developers)
**Phase 3**: 2-4 weeks (1-2 developers)
**Phase 4**: Ongoing (can be done incrementally)

**Total**: ~4-6 weeks for Phases 1-3

---

## Conclusion

This refactoring plan addresses all 30 issues identified in the audit, organized by severity and priority. By following this phased approach:

1. **Phase 1** eliminates critical security vulnerabilities immediately
2. **Phase 2** establishes quality foundations (testing, logging, validation)
3. **Phase 3** improves robustness and scalability
4. **Phase 4** enhances long-term maintainability

Each phase can be tested independently and deployed incrementally, minimizing risk while steadily improving code quality.
