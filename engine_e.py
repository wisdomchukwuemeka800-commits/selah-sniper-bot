from typing import Any, Dict


def compute_conviction(
    engine_b: Dict[str, Any],
    engine_c: Dict[str, Any],
    engine_d: Dict[str, Any],
) -> Dict[str, Any]:
    """Engine E stub: live conviction calibration (0-100)."""
    base = 50 if engine_b.get("passed_b") else 10
    return {
        "ca": engine_b.get("ca"),
        "conviction_score": base,
        "calibration_source": "stub",
    }
  
