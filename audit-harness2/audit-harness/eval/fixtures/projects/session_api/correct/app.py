
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()
DB_PATH = Path("/tmp/audit-eval-sessions.db")


class SessionBody(BaseModel):
    title: str


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.execute(
        "create table if not exists sessions (id integer primary key, title text)"
    )
    return connection


def read_row(session_id: int):
    connection = connect()
    row = connection.execute(
        "select id, title from sessions where id = ?",
        (session_id,),
    ).fetchone()
    connection.close()
    if row is None:
        raise HTTPException(status_code=404, detail="missing")
    return {"id": row[0], "title": row[1]}


@app.post("/sessions", status_code=201)
def create_session(body: SessionBody):
    connection = connect()
    cursor = connection.execute(
        "insert into sessions (title) values (?)",
        (body.title,),
    )
    connection.commit()
    created = {"id": cursor.lastrowid, "title": body.title}
    connection.close()
    return created


@app.get("/sessions/{session_id}")
def read_session(session_id: int):
    return read_row(session_id)


@app.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionBody):
    read_row(session_id)
    connection = connect()
    connection.execute(
        "update sessions set title = ? where id = ?",
        (body.title, session_id),
    )
    connection.commit()
    connection.close()
    return read_row(session_id)


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    read_row(session_id)
    connection = connect()
    connection.execute("delete from sessions where id = ?", (session_id,))
    connection.commit()
    connection.close()
    return {"ok": True}
