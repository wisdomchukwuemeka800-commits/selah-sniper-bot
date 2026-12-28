from typing import Any, Dict


async def dispatch_alert(alert: Dict[str, Any]) -> Dict[str, Any]:
    """Engine F stub: live Telegram alert & execution command layer."""
    return {"dispatched": False, "reason": "stub", "ca": alert.get("ca")}
  
