import os
import sys
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Check if we're running in test mode (unit tests with mocks)
TESTING = "pytest" in sys.modules or os.getenv("TESTING") == "true"

# Database configuration
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
    "database": os.getenv("DB_NAME", "rightmove_scraper"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "test_password" if TESTING else None),
}

# Validate required fields (skip validation for unit tests with mocks)
if not TESTING and not DB_CONFIG["password"]:
    raise ValueError(
        "DB_PASSWORD environment variable is required. "
        "Please set it in your .env file or environment."
    )
