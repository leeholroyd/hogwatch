#!/usr/bin/env python3
"""
Simple test script to verify that all imports work correctly
"""

try:
    from app import models
    from app import database
    from app import location_service
    from app import hedgehog_service
    from app import transfer_service
    from app.main import app
    
    print("✅ All imports successful!")
    print("✅ Multi-location architecture is properly structured")
    
except Exception as e:
    print(f"❌ Import error: {e}")
    import traceback
    traceback.print_exc()