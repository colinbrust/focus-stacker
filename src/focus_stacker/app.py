"""FastAPI application: serves the frontend and the /api routes."""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from serial import SerialException

from .motor import BadReplyError, NotConnectedError
from .routes import router

INDEX = Path(__file__).parent / "static" / "index.html"

app = FastAPI()
app.include_router(router)


@app.exception_handler(NotConnectedError)
def not_connected(request: Request, exc: NotConnectedError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(BadReplyError)
def bad_reply(request: Request, exc: BadReplyError):
    return JSONResponse({"detail": str(exc)}, status_code=502)


@app.exception_handler(SerialException)
def serial_error(request: Request, exc: SerialException):
    """Port missing, busy, no permission, or unplugged while in use."""
    return JSONResponse({"detail": f"Serial port error: {exc}"}, status_code=503)


@app.get("/")
def index():
    return FileResponse(INDEX)
