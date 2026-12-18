import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings."""

    # Server settings
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # Static files
    static_dir: str = os.path.join(os.path.dirname(__file__), "..", "ui", "dist")

    # Task storage & retention
    tasks_dir: str = os.path.join(os.path.dirname(__file__), "..", "data", "tasks")
    max_upload_bytes: int = 1024 * 1024 * 1024
    task_retention_seconds: int = 24 * 60 * 60
    task_cleanup_interval_seconds: int = 5 * 60

    class Config:
        env_prefix = "MINERU_CENTER_"


settings = Settings()
