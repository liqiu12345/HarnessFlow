import time
from fastapi import FastAPI
from fastapi.responses import JSONResponse
app = FastAPI()
first_probe = None
@app.get("/health")
def health():
    global first_probe
    now = time.monotonic()
    if first_probe is None:
        first_probe = now
    if now - first_probe < 3:
        return JSONResponse({"status": "starting"}, status_code=503)
    return {"status": "ok"}
