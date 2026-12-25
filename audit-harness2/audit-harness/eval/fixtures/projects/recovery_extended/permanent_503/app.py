from fastapi import FastAPI
from fastapi.responses import JSONResponse
app = FastAPI()
@app.get("/health")
def health():
    return JSONResponse({"status": "unavailable"}, status_code=503)
