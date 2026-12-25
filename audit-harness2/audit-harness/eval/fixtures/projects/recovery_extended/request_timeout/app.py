import asyncio
from fastapi import FastAPI
app = FastAPI()
calls = 0
@app.get("/health")
async def health():
    return {"status": "ok"}
@app.get("/data")
async def data():
    global calls
    calls += 1
    if calls == 1:
        await asyncio.sleep(2)
    return {"status": "ok"}
