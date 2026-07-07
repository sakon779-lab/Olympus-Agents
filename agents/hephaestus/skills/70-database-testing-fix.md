*** 🐘 DATABASE TESTING FIX (NO EXCUSES) ***
If you get `OperationalError: no such table: ...` during pytest, DO NOT PANIC AND DO NOT SKIP TO DOCKER.
It simply means you forgot to create the tables in the in-memory SQLite database.
✅ FIX IT BY DOING THIS IN YOUR TEST FILE:
```python
from src.main import Base
from sqlalchemy import create_engine

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
Base.metadata.create_all(bind=engine) 
```
