from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os

# Database configuration
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./hogwatch.db")

# Create engine
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {})

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()

# Dependency to get database session
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Initialize database tables
def init_db():
    from . import models
    Base.metadata.create_all(bind=engine)
    
    # Create default location if it doesn't exist
    db = SessionLocal()
    try:
        # Check if any locations exist
        locations = db.query(models.Location).all()
        if not locations:
            # Create default location (the original single location)
            default_location = models.Location(
                name="Default Location",
                address="",
                contact_person="",
                contact_email=""
            )
            db.add(default_location)
            db.commit()
            db.refresh(default_location)
    except Exception as e:
        print(f"Error initializing database: {e}")
        db.rollback()
    finally:
        db.close()