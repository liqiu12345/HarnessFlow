import asyncio
from fastapi import FastAPI
app = FastAPI()
@app.get("/health")
async def health():
    return {"status": "ok"}
@app.get("/data")
async def data():
    await asyncio.sleep(2)
    return {"status": "ok"}
