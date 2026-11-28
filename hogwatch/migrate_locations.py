#!/usr/bin/env python3
"""
Migration script to add location support to existing hogwatch database.
This script should be run after the initial database is created but before running the app.
"""

import os
import sys
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Boolean, ForeignKey
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, relationship
from datetime import datetime

# Add the app directory to Python path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from app.db import engine, SessionLocal
    from app.models import Base
except ImportError as e:
    print(f"Failed to import database modules: {e}")
    sys.exit(1)

def migrate_database():
    """Migrate the existing database to support locations"""
    
    # Create all tables (this will create new ones and update existing)
    Base.metadata.create_all(bind=engine)
    
    # Get a session
    db = SessionLocal()
    
    try:
        # Check if we have any locations already
        from app.models import Location
        
        locations = db.query(Location).all()
        
        if not locations:
            print("No existing locations found. Creating default location...")
            
            # Create the default location (replicating the original single location)
            default_location = Location(
                name="Default Location",
                address="",
                contact_person="",
                contact_email=""
            )
            db.add(default_location)
            db.commit()
            db.refresh(default_location)
            
            print(f"Created default location: {default_location.name}")
        else:
            print(f"Found {len(locations)} existing locations")
            
    except Exception as e:
        print(f"Error during migration: {e}")
        db.rollback()
        raise
    finally:
        db.close()
    
    print("Database migration completed successfully!")

if __name__ == "__main__":
    migrate_database()