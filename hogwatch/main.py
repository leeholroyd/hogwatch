from app.main import app

if __name__ == "__main__":
    import uvicorn
    from app.settings import settings
    uvicorn.run("main:app", host="0.0.0.0", port=settings.port, reload=False)
