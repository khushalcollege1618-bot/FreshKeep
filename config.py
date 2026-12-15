import os
from pathlib import Path
from dotenv import load_dotenv


# --------------------------------------------------
# PROJECT DIRECTORY
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent

# Load environment variables from the local .env file
load_dotenv(BASE_DIR / ".env")


# --------------------------------------------------
# APPLICATION CONFIGURATION
# --------------------------------------------------

class Config:

    # Flask security
    SECRET_KEY = os.getenv("SECRET_KEY")

    if not SECRET_KEY:
        raise RuntimeError(
            "SECRET_KEY is missing. Please configure it in your .env file."
        )

    # MySQL database configuration
    MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
    MYSQL_USER = os.getenv("MYSQL_USER", "foodapp")
    MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD")
    MYSQL_DATABASE = os.getenv(
        "MYSQL_DATABASE",
        "food_expiry_tracker"
    )
    MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))

    if not MYSQL_PASSWORD:
        raise RuntimeError(
            "MYSQL_PASSWORD is missing. Please configure it in your .env file."
        )

    # File upload configuration
    UPLOAD_FOLDER = str(
        BASE_DIR / "static" / "uploads"
    )

    MAX_CONTENT_LENGTH = 8 * 1024 * 1024

    # Allowed image extensions
    ALLOWED_EXTENSIONS = {
        "jpg",
        "jpeg",
        "png",
        "webp"
    }

    # Session configuration
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"