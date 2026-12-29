from typing import Any, Dict


def compute_conviction(
    engine_b: Dict[str, Any],
    engine_c: Dict[str, Any],
    engine_d: Dict[str, Any],
) -> Dict[str, Any]:
    """Engine E: live conviction calibration (0-100) with rug-risk penalty."""
    base = 50 if engine_b.get("passed_b") else 10
    velocity = int(engine_c.get("velocity_score", 0) or 0)
    cto_bonus = 10 if engine_c.get("is_cto") else 0
    smart_buys = int(engine_d.get("smart_money_buys", 0) or 0)
    rug_risk = int(engine_c.get("rugger_risk", 50) or 50)

    rug_penalty = 20 if rug_risk >= 80 else (10 if rug_risk >= 60 else 0)
    raw_score = base + round(velocity * 0.35) + cto_bonus + min(smart_buys * 5, 15) - rug_penalty
    score = max(0, min(100, raw_score))

    return {
        "ca": engine_b.get("ca"),
        "conviction_score": score,
        "narrative": engine_c.get("narrative", "unknown"),
        "rugger_risk": rug_risk,
        "calibration_source": "b+c+d+rug",
    }
    
