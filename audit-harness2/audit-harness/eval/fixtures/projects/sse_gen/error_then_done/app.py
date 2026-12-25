
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()


def stream(chunks):
    def generate():
        for chunk in chunks:
            yield "data: " + chunk + "\n\n"
    return StreamingResponse(generate(), media_type="text/event-stream")

@app.get("/stream")
def read_stream(request: Request):
    if request.query_params.get("mode") == "fail":
        return stream(['{"type":"error","text":"failed"}', '{"type":"done"}'])
    return stream(['{"type":"content","text":"hello"}', '{"type":"done"}'])
