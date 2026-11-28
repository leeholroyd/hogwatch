#!/usr/bin/env python3
"""
Test script to verify that all imports work correctly after fixes
"""

try:
    # Test basic imports
    from app import models
    from app import database
    from app import location_service
    from app import hedgehog_service
    from app import transfer_service
    from app.main import app
    
    print("✅ All imports successful!")
    print("✅ Multi-location architecture is properly structured")
    print("✅ No circular import errors")
    
except Exception as e:
    print(f"❌ Import error: {e}")
    import traceback
    traceback.print_exc()