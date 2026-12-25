from flask import request


def handler():
    eval(request.args.get("q"))
