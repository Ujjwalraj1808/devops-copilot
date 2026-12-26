"""Local web server. Compose maps the host port separately."""

import os

import uvicorn


def main() -> None:
    value = os.environ.get("PORT") or "8000"
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 65535:
        raise SystemExit("PORT must be an integer from 1 to 65535.")
    uvicorn.run("devops_copilot.app:app", host="127.0.0.1", port=int(value), proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
