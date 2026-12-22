import xml.etree.ElementTree as ET

import pytest

from report_bk06 import BACKEND, BROWSER, LIVE_BACKEND, LIVE_BROWSER, acceptance
from report_phase6 import acceptance as rollup

BENCH = "".join(f"BK-06 synthetic benchmark {name}: n=20 p50=1.000ms p95=2.000ms\n"
                for name in ("appointments","audit","proposals","doctors","clinic_transition"))


def suite(classname, names):
    root=ET.Element("testsuite")
    for title in names:
        ET.SubElement(root,"testcase",classname=classname,name=title)
    return root


@pytest.mark.parametrize("fault",["none","skip","failure","duplicate","missing","wrong_sha","missing_migration",
                                  "live_missing","live_browser_failure","no_benchmark","pipeline","stale_prior"])
def test_bk06_report_verification_integrity(fault):
    backend=suite("apps.api.tests.test_hospital_admin",BACKEND)
    browser=suite("private-admin.spec.ts",BROWSER)
    live=suite("apps.api.tests.live_admin_browser",LIVE_BACKEND)
    live_browser=suite("private-admin-live.spec.ts",LIVE_BROWSER)
    if fault in ("skip","failure"):
        ET.SubElement(backend[0],"skipped" if fault=="skip" else "failure")
    if fault=="duplicate":
        ET.SubElement(backend,"testcase",attrib=backend[0].attrib)
    if fault=="missing":
        browser.remove(browser[0])
    if fault=="live_missing":
        live.remove(live[0])
    if fault=="live_browser_failure":
        ET.SubElement(live_browser[0],"failure")
    sha=("6"*40)
    prior={"commit":"5"*40 if fault=="stale_prior" else sha,"exact_head":True,"engineering":"PASS",
           "backend_total":len(backend),"chromium_total":len(browser),"frontend_unit_total":20,"public_messaging":"CLOSED"}
    migrations="BK06 previous revision restored\nUpgrade verified: revision 0016_hospital_admin_rbac"
    log=("" if fault=="no_benchmark" else "...."+BENCH)+f"=== {len(backend)} passed in 1s ===\n"
    report=acceptance(ET.tostring(backend),ET.tostring(browser),log,"" if fault=="missing_migration" else migrations,
                      prior,sha,"7"*40 if fault=="wrong_sha" else sha,"failure" if fault=="pipeline" else "success",
                      ET.tostring(live),ET.tostring(live_browser))
    assert report["engineering"]==report["verified_foundation"]==("PASS" if fault=="none" else "OPEN")
    assert report["public_admin"]=="CLOSED" and report["real_clinic_acceptance"]=="OPEN"
    assert report["production_clinical_activation"]=="CLOSED" and report["real_staff_onboarding"]=="OPEN"
    if fault=="none":
        assert report["open_requirements"]==()
    if fault=="no_benchmark":
        assert report["open_requirements"]==("representative_admin_performance_and_full_security_matrix",)


def test_phase6_rollup_keeps_incomplete_and_wrong_head_tickets_open():
    sha="a"*40
    baseline={"commit":sha,"exact_head":True,"backend_total":80,"frontend_unit_total":20,"chromium_total":65}
    evidence={f"bk0{i}":baseline|{"engineering":"PASS","migration_round_trip":True} for i in range(1,7)}
    evidence["bk02"]["migration"]=True
    evidence["bk01"]["public_otp"]="CLOSED"
    evidence["bk03"]["public_booking"]="CLOSED"
    evidence["bk05"]["public_messaging"]="CLOSED"
    evidence["bk06"].update(public_admin="CLOSED",real_clinic_acceptance="OPEN")
    previous=baseline|{"phase4_preserved":True,"phase5_synthetic_engineering":"PASS"}
    assert rollup(evidence,previous,sha,sha,"success")["phase6_synthetic_engineering"]=="PASS"
    assert rollup(evidence,previous,sha,sha,"success")["phase6_real_world_readiness"]=="OPEN"
    evidence["bk06"]["engineering"]="OPEN"
    assert rollup(evidence,previous,sha,sha,"success")["phase6_synthetic_engineering"]=="OPEN"
    evidence["bk06"].update(engineering="PASS",commit="b"*40)
    assert rollup(evidence,previous,sha,sha,"success")["tickets"]["bk06"]=="OPEN"
    evidence["bk06"].update(commit=sha,real_clinic_acceptance="PASS")
    assert rollup(evidence,previous,sha,sha,"success")["phase6_synthetic_engineering"]=="OPEN"
