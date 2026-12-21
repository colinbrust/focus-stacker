"""Saved motion programs, stored in a JSON file keyed by program name."""
import json
import os
import threading
from pathlib import Path

from pydantic import ValidationError

from .schemas import Program


class ProgramFileError(Exception):
    """The programs file exists but cannot be used."""


class ProgramNotFoundError(Exception):
    """No saved program has that name."""


class ProgramStore:
    """Reads the file on every call, so hand edits take effect without a restart."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self) -> dict[str, Program]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            programs = {}
            for name, fields in data.items():
                programs[name] = Program(name=name, **fields)
            return programs
        except FileNotFoundError:
            return {}
        except ValidationError as e:
            err = e.errors()[0]
            where = " ".join(str(x) for x in (name, *err["loc"]))
            raise ProgramFileError(f"{self.path}: {where}: {err['msg']}") from e
        except (ValueError, TypeError, AttributeError) as e:
            raise ProgramFileError(f"{self.path} is not a valid programs file: {e}") from e

    def _write(self, programs: dict[str, Program]):
        data = {name: p.model_dump(exclude={"name"}) for name, p in programs.items()}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)  # never leave a half-written file behind

    def list(self) -> list[Program]:
        with self.lock:
            return list(self._read().values())

    def get(self, name: str) -> Program:
        with self.lock:
            programs = self._read()
        if name not in programs:
            raise ProgramNotFoundError(f"No program named {name!r}")
        return programs[name]

    def save(self, program: Program):
        with self.lock:
            programs = self._read()
            programs[program.name] = program
            self._write(programs)

    def delete(self, name: str):
        with self.lock:
            programs = self._read()
            if name not in programs:
                raise ProgramNotFoundError(f"No program named {name!r}")
            del programs[name]
            self._write(programs)
