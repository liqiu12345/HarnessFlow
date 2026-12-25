
import time

from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health():
    time.sleep(40)
    return {"status": "ok"}
