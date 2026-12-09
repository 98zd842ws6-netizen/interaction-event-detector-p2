"""Append-only custody ledger with a hash chain (Phase 2)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_PATH = Path(__file__).resolve().parent / "custody_ledger.jsonl"


def _hash(prev: str, payload: Dict[str, Any]) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256((prev + body.hex()).encode("utf-8")).hexdigest()


class Ledger:
    def __init__(self, path: Optional[str] = None):
        self.path = Path(path or DEFAULT_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._last_hash = ""
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in reversed(lines):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            self._seq = int(rec.get("seq", 0))
            self._last_hash = rec.get("hash", "")
            break

    def append(self, kind: str, attempt_id: str = "", **data: Any) -> Dict[str, Any]:
        self._seq += 1
        payload = {"seq": self._seq, "at": time.time(), "kind": kind,
                   "attempt_id": attempt_id, "data": data,
                   "prev": self._last_hash}
        payload["hash"] = _hash(self._last_hash, payload)
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._last_hash = payload["hash"]
        return payload

    @property
    def tail(self) -> Dict[str, Any]:
        return {"seq": self._seq, "hash": self._last_hash}

    def read_all(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def verify(self) -> bool:
        prev = ""
        for rec in self.read_all():
            claimed = rec.pop("hash", "")
            if rec.get("prev") != prev:
                return False
            if _hash(prev, rec) != claimed:
                return False
            prev = claimed
        return True

    def cleanup_complete(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        for rec in reversed(self.read_all()):
            if (rec.get("kind") == "cleanup_complete"
                    and rec.get("attempt_id") == attempt_id):
                return rec
        return None
