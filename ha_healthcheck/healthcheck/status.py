"""Publish Caretaker's state as two sensors so it can go on a dashboard (and the Caretaker card).

sensor.caretaker_status: idle / looking / waiting_for_you / working / done / failed / chatting
sensor.health_check_score: the latest score out of 100
Plain states set through the REST API: local only, nothing is sent anywhere.
"""
import traceback

LABEL = {"investigating": "looking", "awaiting_approval": "waiting_for_you", "running": "working",
         "done": "done", "failed": "failed", "stopped": "idle", "chatting": "chatting"}


def publish_agent(session: dict | None, post=None):
    try:
        if post is None:
            from .collect import rest_post as post
        s = session or {}
        plan = s.get("plan") or {}
        post("/api/states/sensor.caretaker_status", {
            "state": LABEL.get(s.get("status"), "idle"),
            "attributes": {"friendly_name": "Caretaker", "icon": "mdi:shield-home",
                           "pending_steps": sum(1 for x in plan.get("steps", []) if x.get("status") == "pending"),
                           "needs_you": len(plan.get("needs_human") or []),
                           "summary": (plan.get("summary") or s.get("message") or "")[:250],
                           "updated": s.get("finished") or s.get("started")}})
    except Exception:
        traceback.print_exc()


def publish_score(score, findings: int | None = None, post=None):
    try:
        if post is None:
            from .collect import rest_post as post
        post("/api/states/sensor.health_check_score", {
            "state": score, "attributes": {"friendly_name": "Health Check score", "unit_of_measurement": "/100",
                                           "icon": "mdi:heart-pulse", "findings": findings}})
    except Exception:
        traceback.print_exc()
