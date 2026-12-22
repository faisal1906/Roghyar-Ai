"""Independently report BK-06 synthetic engineering from exact-head CI evidence."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

ROLES = ("hospital_admin","appointment_manager","schedule_manager","provider_editor","auditor")
BACKEND = ("test_bk06_facility_scope_and_permission", "test_bk06_live_membership_revision_and_logout",
           "test_bk06_independent_provisioning[signature]", "test_bk06_independent_provisioning[scope]",
           "test_bk06_independent_provisioning[self]", "test_bk06_independent_provisioning[evidence]",
           "test_bk06_database_privileges_and_public_closure", "test_bk06_private_http",
           "test_bk06_clinic_confirmation_binding_and_notification[commit]",
           "test_bk06_clinic_confirmation_binding_and_notification[withdrawal]",
           "test_bk06_clinic_confirmation_binding_and_notification[patient_cancel]",
           *(f"test_bk06_governed_proposal_handoff[{mode}]"
             for mode in ("incorporate","mismatch","foreign","decline","withdrawal")),
           *(f"test_bk06_clinic_revocation_and_race_matrix[{mode}]"
             for mode in ("decision_revoked","approver_revoked","membership_superseded","revoke_race",
                          "staff_race","patient_cancel_race","patient_reschedule_race")),
           "test_bk06_private_http_clinic_mutation", "test_bk06_reminder_handoff_after_clinic_confirmation",
           *(f"test_bk06_attendance_transitions[{case}]" for case in ("complete","no_show","pending","future")),
           *(f"test_bk06_role_security_matrix[{role}]" for role in ROLES),
           "test_bk06_synthetic_admin_benchmark")
BROWSER = ("BK06 private dashboard presents scoped records and clears the in-memory session",
           "BK06 public build does not mount the administration dashboard",
           "BK06 dashboard mutations reuse one idempotency key and never claim verification")
LIVE_BACKEND = ("test_bk06_live_browser_dashboard",)
LIVE_BROWSER = ("BK06 live dashboard applies a signed decision and submits a review request",)
REQUIREMENTS = {
    "facility_rbac_and_independent_provisioning": BACKEND[:8],
    "governed_doctor_and_schedule_submission_handoff": BACKEND[11:16],
    "admin_appointment_mutations_and_concurrency": (*BACKEND[8:11], *BACKEND[16:29]),
    "clinic_acknowledgement_revocation_and_race_matrix": BACKEND[16:23],
    "bk05_reminder_handoff": ("test_bk06_reminder_handoff_after_clinic_confirmation",),
    "dashboard_mutation_sections_and_live_browser_integration": (*BROWSER, *LIVE_BACKEND, *LIVE_BROWSER),
    "representative_admin_performance_and_full_security_matrix": BACKEND[29:],
}
BENCHMARK = re.compile(r"BK-06 synthetic benchmark (\w+): n=\d+ p50=[\d.]+ms p95=[\d.]+ms", re.M)


def passing(xml, classname, names):
    rows = list(ET.fromstring(xml).iter("testcase"))
    identities = [(node.get("classname"),node.get("name")) for node in rows]
    count = Counter(identities)
    good = {key for node,key in zip(rows,identities,strict=True)
            if all(node.find(tag) is None for tag in ("skipped","failure","error"))}
    return len(rows),len(rows)==len(good),{name:"PASS" if count[(classname,name)]==1 and (classname,name) in good
                                         else "OPEN" for name in names}


def acceptance(backend,browser,log,migrations,prior,commit,head,pipeline,live_backend=b"<testsuite/>",
               live_browser=b"<testsuite/>"):
    total, backend_ok, backend_cases = passing(backend,"apps.api.tests.test_hospital_admin",BACKEND)
    chromium, chromium_ok, browser_cases = passing(browser,"private-admin.spec.ts",BROWSER)
    _, live_ok, live_cases = passing(live_backend,"apps.api.tests.live_admin_browser",LIVE_BACKEND)
    _, live_browser_ok, live_browser_cases = passing(live_browser,"private-admin-live.spec.ts",LIVE_BROWSER)
    exact=bool(re.fullmatch(r"[0-9a-f]{40}",commit)) and commit==head
    totals=re.findall(r"^=+ (\d+) passed(?:, \d+ warnings?)? in .* =+$",log,re.M)
    benchmarks=set(BENCHMARK.findall(log))
    migration=all(item in migrations for item in ("BK06 previous revision restored",
                                                  "Upgrade verified: revision 0016_hospital_admin_rbac"))
    previous=(prior.get("commit")==commit and prior.get("exact_head") is True and prior.get("engineering")=="PASS"
              and prior.get("backend_total")==total and prior.get("chromium_total")==chromium
              and type(prior.get("frontend_unit_total")) is int and prior["frontend_unit_total"]>0
              and prior.get("public_messaging")=="CLOSED")
    coverage=backend_cases|browser_cases|live_cases|live_browser_cases
    requirements={name:"PASS" if all(coverage[item]=="PASS" for item in items) else "OPEN"
                  for name,items in REQUIREMENTS.items()}
    if benchmarks!={"appointments","audit","proposals","doctors","clinic_transition"}:
        requirements["representative_admin_performance_and_full_security_matrix"]="OPEN"
    verified=(exact and backend_ok and chromium_ok and live_ok and live_browser_ok and totals==[str(total)]
              and migration and previous and pipeline=="success" and set(requirements.values())=={"PASS"})
    return {"commit":commit,"exact_head":exact,"engineering":"PASS" if verified else "OPEN",
            "verified_foundation":"PASS" if verified else "OPEN","requirements":requirements,
            "coverage":coverage,"open_requirements":tuple(k for k,v in requirements.items() if v!="PASS"),
            "migration_round_trip":migration,"backend_total":total,"frontend_unit_total":prior.get("frontend_unit_total"),
            "chromium_total":chromium,"previous_engineering":previous,"benchmark_scope":"disposable_ci_not_production",
            "public_admin":"CLOSED","real_staff_onboarding":"OPEN","real_clinic_acceptance":"OPEN",
            "production_clinical_activation":"CLOSED"}


def main():
    temp=Path(os.environ["RUNNER_TEMP"])
    commit=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()

    def read(name):
        return (temp/name).read_text(encoding="utf-8")

    try:
        result=acceptance((temp/"phase3-backend.xml").read_bytes(),(temp/"phase3-browser.xml").read_bytes(),
                          read("phase2-backend.log"),read("bk06-migrations.log"),json.loads(read("bk05-acceptance.json")),
                          commit,os.environ["VERIFIED_HEAD"],os.environ["REGRESSION_STATUS"],
                          (temp/"bk06-live.xml").read_bytes(),(temp/"bk06-live-browser.xml").read_bytes())
    except (OSError,ValueError,TypeError,KeyError,ET.ParseError):
        result={"commit":commit,"engineering":"OPEN","verified_foundation":"OPEN","reason":"invalid_or_missing_evidence"}
    (temp/"bk06-acceptance.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    return int(result["engineering"]!="PASS")


if __name__=="__main__":
    raise SystemExit(main())
