"""SYNTHETIC DEVELOPMENT ONLY. Drives the private dashboard UI against the real admin API and disposable PostgreSQL.

Run explicitly in CI after the browser toolchain is installed. It is not collected by the default backend run.
"""
import os
from pathlib import Path
import shutil
import socket
import subprocess
from threading import Thread
from time import sleep

from sqlalchemy import text
import uvicorn

from test_hospital_admin import *  # noqa: F401,F403 - reuse the synthetic fixtures and helpers.
from test_hospital_admin import ORIGIN, Clinic
from roghyar.admin_http import private_admin_router
from roghyar.main import create_app, engine

WEB = Path(__file__).resolve().parents[2] / "web"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_bk06_live_browser_dashboard(notifications, administration):
    clinic = Clinic(notifications, administration)
    _, _, service, login, _, _, enroll, _ = administration
    subject, proof, _ = clinic.enroll(role="hospital_admin")
    decision = clinic.decision(subject)
    private = create_app(production=False)
    private.include_router(private_admin_router(login, service, origin=ORIGIN, clinic=clinic.ops))
    port = free_port()
    # The API sits behind TLS termination; only the loopback proxy may assert the forwarded scheme.
    server = uvicorn.Server(uvicorn.Config(private, host="127.0.0.1", port=port, log_level="warning",
                                           access_log=False, proxy_headers=True, forwarded_allow_ips="127.0.0.1"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            sleep(0.1)
        assert server.started
        command = [shutil.which("npx") or "npx", "playwright", "test", "--config", "playwright.live.config.ts",
                   "--reporter=list,junit"]
        environment = os.environ | {
            "LIVE_ADMIN_API": f"http://127.0.0.1:{port}", "LIVE_ADMIN_ORIGIN": ORIGIN, "LIVE_ADMIN_PROOF": proof,
            "LIVE_ADMIN_APPOINTMENT": str(clinic.appointment.id), "LIVE_ADMIN_DECISION": str(decision.id),
            "LIVE_ADMIN_DOCTOR": str(administration[0].doctor_id), "LIVE_ADMIN_REVISION": str(administration[0].revision),
            "PLAYWRIGHT_JUNIT_OUTPUT_FILE": os.environ.get("BK06_LIVE_BROWSER_XML", str(WEB / "live-admin.xml")),
        }
        result = subprocess.run(command, cwd=WEB, env=environment, timeout=240, check=False)
        assert result.returncode == 0
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    # The browser actions changed real records through the restricted roles.
    assert clinic.state().status == "confirmed"
    assert len(notifications.jobs("clinic_confirmed")) == 1
    with engine.begin() as owner:
        assert owner.scalar(text("SELECT count(*) FROM roghyar.staff_audit WHERE actor=:id"), {"id": subject}) == 1
        assert owner.scalar(text("""
            SELECT bool_and(revoked_at IS NOT NULL) FROM roghyar.staff_sessions WHERE subject=:id
        """), {"id": subject}) is True
    assert not notifications.providers["sms"].calls
