from flask import request


def handler():
    param = request.args.get("q")
    run = eval
    run(param)
