from typing import Any, Dict


def compute_conviction(
    engine_b: Dict[str, Any],
    engine_c: Dict[str, Any],
    engine_d: Dict[str, Any],
) -> Dict[str, Any]:
    """Engine E: live conviction calibration (0-100)."""
    base = 50 if engine_b.get("passed_b") else 10
    velocity = int(engine_c.get("velocity_score", 0) or 0)
    cto_bonus = 10 if engine_c.get("is_cto") else 0
    smart_buys = int(engine_d.get("smart_money_buys", 0) or 0)

    score = min(100, base + round(velocity * 0.35) + cto_bonus + min(smart_buys * 5, 15))
    return {
        "ca": engine_b.get("ca"),
        "conviction_score": score,
        "narrative": engine_c.get("narrative", "unknown"),
        "calibration_source": "b+c+d",
    }
    
