from flask import request


def handler(cur):
    user = request.form.get("user")
    sql = f"SELECT name FROM users WHERE name = '{user}'"
    cur.execute(sql)
