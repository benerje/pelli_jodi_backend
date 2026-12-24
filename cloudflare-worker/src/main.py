from fastapi import FastAPI
from workers import asgi

app = FastAPI(
    title="PelliJodi API",
    description="PelliJodi Matrimony Backend",
    version="1.0.0",
)


@app.get("/")
async def home():
    return {
        "application": "PelliJodi",
        "message": "API is running successfully",
    }


@app.get("/health")
async def health():
    return {"status": "healthy"}


@app.get("/api/test")
async def test():
    return {"message": "Hello from PelliJodi"}


Default = asgi.entrypoint(app)
