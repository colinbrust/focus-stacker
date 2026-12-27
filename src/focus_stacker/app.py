"""FastAPI application: serves the frontend and the /api routes."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from serial import SerialException

from .motor import BadReplyError, NotConnectedError
from .programs import ProgramFileError, ProgramNotFoundError
from .routes import AXES, red, router, runner, sony
from .runner import ProgramRejectedError, ProgramRunningError
from .shots import PlanError

INDEX = Path(__file__).parent / "static" / "index.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    if runner.cancel():  # don't leave a job's move going after the server exits
        for axis in AXES:
            if axis.motor.connected:
                try:
                    axis.motor.send("X")
                except Exception:
                    pass
    red.close()  # stops recording if it was
    sony.close()


app = FastAPI(lifespan=lifespan)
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


@app.exception_handler(ProgramRunningError)
@app.exception_handler(ProgramRejectedError)
def program_conflict(request: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(PlanError)
def plan_error(request: Request, exc: PlanError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(ProgramNotFoundError)
def program_not_found(request: Request, exc: ProgramNotFoundError):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ProgramFileError)
def program_file_error(request: Request, exc: ProgramFileError):
    return JSONResponse({"detail": str(exc)}, status_code=500)


@app.get("/")
def index():
    return FileResponse(INDEX)
