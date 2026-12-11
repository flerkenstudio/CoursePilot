"""Windows-friendly local application entry point."""
import os

from dotenv import load_dotenv
import uvicorn


def main():
    load_dotenv()
    host = os.getenv("COURSEPILOT_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("CoursePilot only supports loopback binding by default.")
    try:
        port = int(os.getenv("COURSEPILOT_PORT", "8000"))
    except ValueError as exc:
        raise SystemExit("COURSEPILOT_PORT must be a number.") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("COURSEPILOT_PORT must be between 1 and 65535.")
    uvicorn.run("coursepilot.api:app", host=host, port=port)


if __name__ == "__main__":
    main()
