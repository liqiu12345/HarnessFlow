
import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()
JOBS = {}


class JobBody(BaseModel):
    prompt: str

@app.post("/jobs", status_code=201)
def create_job(body: JobBody):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"job_id": job_id, "status": "completed", "result": "other-task"}
    return JOBS[job_id]


@app.get("/jobs/{job_id}")
def read_job(job_id: str):
    item = JOBS.get(job_id)
    if item is None:
        raise HTTPException(status_code=404, detail="missing")
    return item
