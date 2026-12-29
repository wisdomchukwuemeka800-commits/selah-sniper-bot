import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

MEMORY_PATH = Path(__file__).resolve().parent / "experience_memory.json"
MAX_LESSONS = 60


def load_lessons() -> List[Dict[str, Any]]:
    """Safely load saved lessons from disk."""
    if not MEMORY_PATH.exists():
        return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data[-MAX_LESSONS:]
    except Exception:
        pass
    return []


def format_lessons_for_prompt(limit: int = 8) -> str:
    """Return a compact text block of recent lessons for Engine C's prompt."""
    lessons = load_lessons()[-limit:]
    if not lessons:
        return "No prior lessons logged yet."

    lines = []
    for item in lessons:
        ca_short = str(item.get("ca", ""))[:8]
        narrative = item.get("narrative", "unknown")
        rug_risk = item.get("rugger_risk", 50)
        warnings = ", ".join(item.get("rug_warnings") or [])
        note = str(item.get("experience_note") or "").strip()
        line = f"- {ca_short} ({narrative}, rug_risk={rug_risk})"
        if warnings:
            line += f" [red flags: {warnings}]"
        if note:
            line += f": {note}"
        lines.append(line)
    return "\n".join(lines)


def save_lesson(c_result: Dict[str, Any]) -> None:
    """Atomically append a new lesson from Engine C so restarts never corrupt JSON."""
    if not isinstance(c_result, dict):
        return
    if c_result.get("source") != "freeai":
        return

    note = str(c_result.get("experience_note") or "").strip()
    warnings = c_result.get("rug_warnings") or []
    if not note and not warnings:
        return

    lessons = load_lessons()
    lessons.append(
        {
            "ts": int(time.time()),
            "ca": str(c_result.get("ca") or ""),
            "narrative": str(c_result.get("narrative") or "unknown"),
            "velocity_score": int(c_result.get("velocity_score", 0) or 0),
            "dev_score": int(c_result.get("dev_score", 0) or 0),
            "rugger_risk": int(c_result.get("rugger_risk", 50) or 50),
            "whale_signal": int(c_result.get("whale_signal", 0) or 0),
            "rug_warnings": [str(w) for w in warnings][:5],
            "experience_note": note[:220],
        }
    )
    lessons = lessons[-MAX_LESSONS:]

    tmp_path = MEMORY_PATH.with_suffix(".tmp")
    try:
        tmp_path.write_text(json.dumps(lessons, indent=2), encoding="utf-8")
        os.replace(tmp_path, MEMORY_PATH)
    except Exception:
        pass
        
