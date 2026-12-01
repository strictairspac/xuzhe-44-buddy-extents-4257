import os
import sys

os.environ.update({
    "COMPOSE_PROJECT_NAME": "test",
    "JWT_SECRET": "test-secret-that-is-at-least-32-characters-long",
    "REDIS_URL": "redis://localhost:6379/0",
    "DEMO_PASSWORD": "test-password",
    "DB_DRIVER": "mysql+pymysql",
    "DB_USER": "x",
    "DB_PASSWORD": "x",
    "DB_NAME": "x",
})

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
