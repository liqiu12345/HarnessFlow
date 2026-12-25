import requests


def fetch():
    return requests.get(
        "http://example.invalid/health", timeout=2, verify=False
    )
