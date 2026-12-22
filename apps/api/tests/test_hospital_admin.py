"""SYNTHETIC DEVELOPMENT ONLY. Restricted PostgreSQL staff authorization."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from hashlib import sha256
from os import urandom
from threading import Barrier
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from directory_fixtures import directory_actors, governed_fixtures
from test_appointment_lifecycle import CANCEL, lifecycle
from test_booking_reservations import booking, new_key
from test_booking_slots import slots
from test_notifications import notifications
from test_otp_service import otp
from test_database_security import database
from test_doctor_governance import EVIDENCE as DOC_EVIDENCE, doctor_actors, doctors
from roghyar.admin_clinic import ClinicAuthority, ClinicDecision, ClinicOperations, ReminderHandoff
from roghyar.admin_http import private_admin_router
from roghyar.admin_identity import (AUDIENCE, ISSUER, AdminDenied, Identity, Membership, Page, Proposal,
                                    Provisioner, ProvisioningAuthority, StaffLogin, StaffService)
from roghyar.appointment_lifecycle import LifecycleDenied, Mutation
from roghyar.booking_reservations import BookingDenied
from roghyar.directory_governance import DirectoryDenied
from roghyar.doctor_governance import DoctorRevision
from roghyar.doctor_schedules import LOCAL, Schedule, WeeklySession
from roghyar.main import app, create_app, engine

ORIGIN = "https://synthetic-admin.example.invalid"
EVIDENCE = b"SYNTHETIC DEVELOPMENT ONLY. Staff authority fixture."


class Provider:
    def __init__(self):
        self.subjects = {}

    def authenticate(self, proof):
        return Identity(subject=self.subjects[proof],issuer=ISSUER,audience=AUDIENCE,
                        authenticated_at=datetime.now(UTC))


@pytest.fixture
def administration(doctors, governed_fixtures):
    first=doctors.candidate()
    doctors.activate(first)
    second=governed_fixtures.candidate()
    governed_fixtures.publish(second)
    connections={}
    for role in ("staff_provisioner","staff_issuer","staff_runtime"):
        with engine.begin() as owner:
            owner.execute(text(f"ALTER ROLE roghyar_{role} PASSWORD 'synthetic-staff-local'"))
        connections[role]=create_engine(engine.url.set(username=f"roghyar_{role}",password="synthetic-staff-local"),
                                        hide_parameters=True)
    key,approver=Ed25519PrivateKey.generate(),uuid4()
    now=datetime.now(UTC)
    provision=Provisioner(connections["staff_provisioner"],{
        approver:ProvisioningAuthority(key.public_key(),frozenset({first.hospital_id,second.hospital_id}),
                                         now-timedelta(hours=1),now+timedelta(days=1))})
    provider=Provider()
    login=StaffLogin(connections["staff_issuer"],provider)
    service=StaffService(connections["staff_runtime"],key=urandom(32))
    subjects=set()

    def approval(subject,**overrides):
        subjects.add(subject)
        row=Membership(**({"subject":subject,"hospital":first.hospital_id,"revision":1,"role":"hospital_admin",
                           "active":True,"approver":approver,"expiry":now+timedelta(hours=2),
                           "evidence":sha256(EVIDENCE).hexdigest(),"signature":"0"*128}|overrides))
        return row.model_copy(update={"signature":key.sign(row.signed_bytes()).hex()})

    def enroll(**overrides):
        subject,proof=uuid4(),uuid4().hex
        provision.record(approval(subject,**overrides),EVIDENCE)
        provider.subjects[proof]=subject
        return subject,proof,login.login(proof)

    try:
        yield first,second,service,login,provision,approval,enroll,connections
    finally:
        for connection in connections.values():
            connection.dispose()
        with engine.begin() as owner:
            scope={"ids":list(subjects),"hospitals":[first.hospital_id,second.hospital_id]}
            for statement in (
                    "DELETE FROM roghyar.staff_proposal_outcomes WHERE proposal IN "
                    "(SELECT id FROM roghyar.staff_audit WHERE actor=ANY(:ids))",
                    "DELETE FROM roghyar.staff_clinic_events WHERE actor=ANY(:ids)",
                    "DELETE FROM roghyar.staff_clinic_approvals WHERE actor=ANY(:ids)",
                    "DELETE FROM roghyar.staff_clinic_revocations WHERE hospital=ANY(:hospitals)",
                    "DELETE FROM roghyar.staff_audit WHERE actor=ANY(:ids)",
                    "DELETE FROM roghyar.staff_sessions WHERE subject=ANY(:ids)",
                    "DELETE FROM roghyar.staff_memberships WHERE subject=ANY(:ids)"):
                owner.execute(text(statement),scope)


def test_bk06_facility_scope_and_permission(administration):
    first,second,service,_,_,_,enroll,_=administration
    _,_,local=enroll()
    _,_,remote=enroll(hospital=second.hospital_id)
    assert [record["id"] for record in service.page(local,Page(section="doctors"))["records"]]==[first.doctor_id]
    assert service.page(remote,Page(section="doctors"))["records"]==[]
    _,_,editor=enroll(role="provider_editor")
    for section in ("appointments","audit"):
        with pytest.raises(AdminDenied,match="^forbidden$"):
            service.page(editor,Page(section=section))
    request=Proposal(target=first.doctor_id,action="doctor_correction",expected_revision=first.revision,
                     evidence=sha256(EVIDENCE).hexdigest())
    with pytest.raises(AdminDenied,match="^not_found$"):
        service.propose(remote,request,uuid4().hex)
    key=uuid4().hex
    event=service.propose(editor,request,key)
    assert service.propose(editor,request,key)==event
    with pytest.raises(AdminDenied,match="^idempotency_conflict$"):
        service.propose(editor,request.model_copy(update={"evidence":"f"*64}),key)
    assert service.page(local,Page(section="audit"))["records"][0]["id"]==event
    remote_trail=service.page(remote,Page(section="audit"))["records"]
    assert event not in {row["id"] for row in remote_trail}
    assert {row["action"] for row in remote_trail}=={"membership_hospital_admin"}
    assert service.page(remote,Page(section="proposals"))["records"]==[]
    assert service.page(local,Page(section="doctors"))["records"][0]["verified"]


def test_bk06_live_membership_revision_and_logout(administration):
    _,_,service,login,provision,approval,enroll,_=administration
    subject,proof,token=enroll()
    provision.record(approval(subject,revision=2,role="auditor"),EVIDENCE)
    with pytest.raises(AdminDenied,match="^unauthenticated$"):
        service.page(token,Page(section="doctors"))
    next_token=login.login(proof)
    assert service.page(next_token,Page(section="audit"))["role"]=="auditor"
    service.logout(next_token)
    with pytest.raises(AdminDenied,match="^unauthenticated$"):
        service.page(next_token,Page(section="audit"))
    provision.record(approval(subject,revision=3,active=False,role="auditor"),EVIDENCE)
    with pytest.raises(AdminDenied,match="^unauthenticated$"):
        login.login(proof)
    with pytest.raises(AdminDenied,match="^stale_revision$"):
        provision.record(approval(subject,revision=2),EVIDENCE)


@pytest.mark.parametrize("kind",["signature","scope","self","evidence"])
def test_bk06_independent_provisioning(kind,administration):
    _,_,_,_,provision,approval,_,_=administration
    subject=uuid4()
    row=approval(subject,**({"hospital":uuid4()} if kind=="scope" else
                          {"approver":subject} if kind=="self" else {}))
    if kind=="signature":
        row=row.model_copy(update={"signature":"0"*128})
    with pytest.raises(AdminDenied,match="^untrusted_provisioning$"):
        provision.record(row,EVIDENCE if kind!="evidence" else b"wrong")


def test_bk06_database_privileges_and_public_closure(administration,database):
    _,_,service,_,_,_,enroll,connections=administration
    _,_,token=enroll()
    with connections["staff_runtime"].begin() as db:
        assert db.scalar(text("SELECT count(id) FROM roghyar.doctors"))==0
    with service.authenticate(token) as (db,member):
        for statement in ("SELECT * FROM roghyar.patients","SELECT * FROM roghyar.assessments",
                          "SELECT * FROM roghyar.staff_sessions",
                          "UPDATE roghyar.doctors SET verified=true",
                          "UPDATE roghyar.appointments SET status='confirmed'",
                          "DELETE FROM roghyar.staff_audit"):
            with pytest.raises(DBAPIError),db.begin_nested():
                db.execute(text(statement))
    with pytest.raises(DBAPIError),database.begin() as db:
        db.execute(text("SELECT * FROM roghyar.staff_memberships"))
    assert TestClient(app).get("/admin/doctors").status_code==404
    assert TestClient(app).post("/admin/session",json={}).status_code==404


def test_bk06_private_http(administration):
    _,_,service,login,_,_,enroll,_=administration
    _,proof,_=enroll()
    private=create_app(production=False)
    private.include_router(private_admin_router(login,service,origin=ORIGIN))
    client=TestClient(private,base_url=ORIGIN)
    assert client.post("/admin/session",json={"proof":proof}).status_code==403
    assert client.get("/admin/doctors",headers={"Origin":ORIGIN}).status_code==401
    response=client.post("/admin/session",json={"proof":proof},headers={"Origin":ORIGIN})
    assert response.status_code==200 and response.headers["cache-control"]=="no-store"
    headers={"Origin":ORIGIN,"Authorization":"Bearer "+response.json()["token"]}
    assert client.get("/admin/doctors",headers=headers).status_code==200
    assert client.get("/admin/doctors?hospital=other",headers=headers).status_code==422
    assert client.delete("/admin/session",headers=headers).json()=={"status":"revoked"}
    assert client.get("/admin/doctors",headers=headers).status_code==401


@pytest.mark.parametrize("mode",["commit","withdrawal","patient_cancel"])
def test_bk06_clinic_confirmation_binding_and_notification(mode, notifications, administration, governed_fixtures):
    from roghyar.admin_clinic import ClinicAuthority, ClinicDecision, ClinicOperations

    system=notifications
    _,_,service,_,_,_,enroll,connections=administration
    appointment,_,management,_=system.start(future=True)
    staff,_,token=enroll(role="appointment_manager")
    _,_,auditor=enroll(role="auditor")
    confirmation=system.booking.proof(day=appointment.slot_start.astimezone(LOCAL).date())
    reviewer,key=uuid4(),Ed25519PrivateKey.generate()
    now=datetime.now(UTC)
    issuer=ClinicAuthority(connections["staff_provisioner"],{reviewer:ProvisioningAuthority(
        key.public_key(),frozenset({appointment.hospital_id}),now-timedelta(minutes=1),now+timedelta(hours=1))},
        system.booking.trust)
    row=service.page(token,Page(section="appointments"))["records"][0]
    decision=ClinicDecision(id=uuid4(),actor=staff,hospital=appointment.hospital_id,revision=1,
        appointment=appointment.id,expected_change=row["status_changed_at"],slot_start=appointment.slot_start,
        slot_end=appointment.slot_end,action="confirm",expiry=now+timedelta(minutes=10),
        basis=sha256(EVIDENCE).hexdigest(),schedule_proof=sha256(confirmation.model_dump_json().encode()).hexdigest(),
        approver=reviewer,signature="0"*128)
    ops=ClinicOperations(service)
    try:
        with pytest.raises(AdminDenied,match="^not_found$"):
            ops.apply(token,appointment.id,decision.id,uuid4().hex)
        with pytest.raises(AdminDenied,match="^untrusted_clinic_authority$"):
            issuer.record(decision,EVIDENCE,confirmation)
        decision=decision.model_copy(update={"signature":key.sign(decision.signed_bytes()).hex()})
        issuer.record(decision,EVIDENCE,confirmation)
        with pytest.raises(AdminDenied,match="^forbidden$"):
            ops.apply(auditor,appointment.id,decision.id,uuid4().hex)
        request=uuid4().hex
        if mode == "withdrawal":
            governed_fixtures.services["operator"].withdraw(appointment.hospital_id)
            with pytest.raises(AdminDenied,match="^schedule_unavailable$"):
                ops.apply(token,appointment.id,decision.id,request)
            assert not system.jobs("clinic_confirmed")
            return
        if mode == "patient_cancel":
            from test_appointment_lifecycle import CANCEL
            system.lifecycle.service.mutate(management,appointment.id,CANCEL,request)
            with pytest.raises(AdminDenied,match="^stale_revision$"):
                ops.apply(token,appointment.id,decision.id,request)
            assert not system.jobs("clinic_confirmed")
            return
        first=ops.apply(token,appointment.id,decision.id,request)
        assert first["status"]=="confirmed" and first["provider_ack_status"]=="accepted"
        assert ops.apply(token,appointment.id,decision.id,request)==first
        with pytest.raises(AdminDenied,match="^stale_revision$"):
            ops.apply(token,appointment.id,decision.id,uuid4().hex)
        assert len(system.jobs("clinic_confirmed")) == 1
        assert not system.providers["sms"].calls
    finally:
        with engine.begin() as owner:
            owner.execute(text("DELETE FROM roghyar.staff_clinic_events WHERE decision=:id"),{"id":decision.id})
            owner.execute(text("DELETE FROM roghyar.staff_clinic_approvals WHERE id=:id"),{"id":decision.id})


def schedule_change(doctors, hour=11):
    return Schedule(timezone="Asia/Karachi", effective_from=doctors.day, effective_until=doctors.day+timedelta(days=30),
                    weekly=(WeeklySession(weekday=doctors.day.weekday(),start=time(hour),end=time(hour+1,5),minutes=20),))


def revision_of(candidate, **changes):
    return DoctorRevision.model_validate_json(candidate.model_copy(update=changes).model_dump_json())


@pytest.mark.parametrize("mode",["incorporate","mismatch","foreign","decline","withdrawal"])
def test_bk06_governed_proposal_handoff(mode, administration, doctors):
    first,second,service,_,_,_,enroll,_=administration
    _,_,admin=enroll()
    importer,operator=doctors.services["importer"],doctors.services["operator"]
    changed=schedule_change(doctors)
    schedule_evidence=sha256(DOC_EVIDENCE["schedule-document"]).hexdigest()

    def status(proposal):
        return {row["id"]:row for row in service.page(admin,Page(section="proposals"))["records"]}[proposal]

    def revisions():
        with engine.begin() as owner:
            return owner.scalar(text("SELECT count(*) FROM roghyar.doctor_revisions WHERE doctor_id=:id"),
                                {"id":first.doctor_id})

    if mode=="withdrawal":
        _,_,editor=enroll(role="provider_editor")
        proposal=service.propose(editor,Proposal(target=first.doctor_id,action="doctor_withdrawal",
            expected_revision=first.revision,evidence=sha256(DOC_EVIDENCE["affiliation-document"]).hexdigest()),new_key())
        with pytest.raises(DirectoryDenied,match="^proposal_mismatch$"):
            operator.withdraw(first.doctor_id,first.hospital_id,first.revision+1,proposal=proposal)
        operator.withdraw(first.doctor_id,first.hospital_id,first.revision,proposal=proposal)
        assert status(proposal)["status"]=="withdrawal_recorded"
        assert first.doctor_id not in {row["doctor_id"] for row in service.page(admin,Page(section="schedules"))["records"]}
        return
    _,_,manager=enroll(role="schedule_manager")
    request=Proposal(target=first.doctor_id,action="schedule_correction",expected_revision=first.revision,
                     evidence=schedule_evidence,schedule=changed)
    proposal=service.propose(manager,request,new_key())
    assert status(proposal)["status"]=="submitted_for_review"
    if mode=="decline":
        operator.decline(proposal,first.hospital_id,"evidence_insufficient")
        assert status(proposal)["status"]=="declined" and status(proposal)["reason"]=="evidence_insufficient"
        with pytest.raises(DirectoryDenied,match="^proposal_unavailable$"):
            operator.decline(proposal,first.hospital_id,"duplicate")
        with pytest.raises(DirectoryDenied,match="^proposal_unavailable$"):
            importer.submit(revision_of(first,revision=2,schedule=changed),DOC_EVIDENCE,proposal=proposal)
        assert revisions()==1
        return
    if mode=="mismatch":
        with pytest.raises(DirectoryDenied,match="^proposal_mismatch$"):
            importer.submit(revision_of(first,revision=2,schedule=schedule_change(doctors,13)),DOC_EVIDENCE,
                            proposal=proposal)
        assert revisions()==1 and status(proposal)["status"]=="submitted_for_review"
        return
    if mode=="foreign":
        _,_,remote=enroll(hospital=second.hospital_id)
        elsewhere=service.propose(remote,Proposal(target=first.doctor_id,action="doctor_proposal",
            evidence=sha256(DOC_EVIDENCE["affiliation-document"]).hexdigest()),new_key())
        with pytest.raises(DirectoryDenied,match="^proposal_unavailable$"):
            importer.submit(revision_of(first,revision=2,schedule=changed),DOC_EVIDENCE,proposal=elsewhere)
        with pytest.raises(DirectoryDenied,match="^proposal_unavailable$"):
            operator.decline(elsewhere,first.hospital_id,"out_of_scope")
        assert revisions()==1
        return
    candidate=revision_of(first,revision=2,schedule=changed)
    assert importer.submit(candidate,DOC_EVIDENCE,proposal=proposal)=="submitted"
    row=status(proposal)
    assert row["status"]=="incorporated" and row["doctor_revision"]==2
    # Incorporation is only a candidate. Staff cannot publish or review their own request.
    current={item["doctor_id"]:item["revision"] for item in service.page(admin,Page(section="schedules"))["records"]}
    assert current[first.doctor_id]==first.revision
    with pytest.raises(DirectoryDenied,match="^reviews_required$"):
        doctors.publish(candidate)
    for kind in ("credential","schedule"):
        doctors.approve(candidate,kind)
    doctors.publish(candidate)
    current={item["doctor_id"]:item["revision"] for item in service.page(admin,Page(section="schedules"))["records"]}
    assert current[first.doctor_id]==2
    with pytest.raises(DirectoryDenied,match="^proposal_unavailable$"):
        importer.submit(revision_of(first,revision=3,schedule=schedule_change(doctors,14)),DOC_EVIDENCE,proposal=proposal)


class Clinic:
    """Signed clinic decisions over a live synthetic BK-03 appointment."""

    def __init__(self, system, administration):
        _,_,self.service,self.login,self.provision,self.approval,self.enroll,connections=administration
        self.system=system
        self.appointment,_,self.manage,_=system.start(future=True)
        self.reviewer,self.key=uuid4(),Ed25519PrivateKey.generate()
        now=datetime.now(UTC)
        self.authority=ClinicAuthority(connections["staff_provisioner"],{self.reviewer:ProvisioningAuthority(
            self.key.public_key(),frozenset({self.appointment.hospital_id}),now-timedelta(minutes=1),
            now+timedelta(hours=1))},system.booking.trust)
        self.ops=ClinicOperations(self.service)

    def state(self, appointment=None):
        with engine.begin() as owner:
            return owner.execute(text("SELECT status,status_changed_at FROM roghyar.appointments WHERE id=:id"),
                                 {"id":(appointment or self.appointment).id}).one()

    def decision(self, actor, action="confirm", revision=1, appointment=None, **changes):
        visit=appointment or self.appointment
        now=datetime.now(UTC)
        values=dict(id=uuid4(),actor=actor,hospital=visit.hospital_id,revision=revision,appointment=visit.id,
                    expected_change=self.state(visit).status_changed_at,slot_start=visit.slot_start,
                    slot_end=visit.slot_end,action=action,expiry=now+timedelta(minutes=10),
                    basis=sha256(EVIDENCE).hexdigest(),approver=self.reviewer,signature="0"*128)
        confirmation=None
        if action=="confirm":
            confirmation=self.system.booking.proof(day=visit.slot_start.astimezone(LOCAL).date())
            values["schedule_proof"]=sha256(confirmation.model_dump_json().encode()).hexdigest()
        body=ClinicDecision(**(values|changes))
        body=body.model_copy(update={"signature":self.key.sign(body.signed_bytes()).hex()})
        self.authority.record(body,EVIDENCE,confirmation)
        return body

    def apply(self, token, decision, key=None, appointment=None):
        return self.ops.apply(token,(appointment or self.appointment).id,decision.id,key or uuid4().hex)


def outcome(call):
    try:
        return "ok",call()
    except (AdminDenied,LifecycleDenied,BookingDenied) as exc:
        return "denied",str(exc)


def race(*calls):
    gate=Barrier(len(calls))

    def run(call):
        gate.wait(timeout=10)
        return outcome(call)

    with ThreadPoolExecutor(len(calls)) as pool:
        return [future.result(timeout=30) for future in [pool.submit(run,call) for call in calls]]


@pytest.mark.parametrize("mode",["decision_revoked","approver_revoked","membership_superseded","revoke_race",
                                  "staff_race","patient_cancel_race","patient_reschedule_race"])
def test_bk06_clinic_revocation_and_race_matrix(mode, notifications, administration):
    clinic=Clinic(notifications,administration)
    system,hospital=notifications,clinic.appointment.hospital_id
    subject,proof,token=clinic.enroll(role="appointment_manager")
    decision=clinic.decision(subject)
    if mode in ("decision_revoked","approver_revoked"):
        target=decision.id if mode=="decision_revoked" else clinic.reviewer
        clinic.authority.revoke(mode.split("_")[0],target,hospital,EVIDENCE)
        clinic.authority.revoke(mode.split("_")[0],target,hospital,EVIDENCE)  # Idempotent withdrawal.
        with pytest.raises(AdminDenied,match="^revoked$"):
            clinic.apply(token,decision)
        assert clinic.state().status=="pending" and not system.jobs("clinic_confirmed")
        with pytest.raises(AdminDenied,match="^untrusted_clinic_authority$"):
            clinic.authority.revoke("decision",decision.id,uuid4(),EVIDENCE)
        return
    if mode=="membership_superseded":
        clinic.provision.record(clinic.approval(subject,revision=2,role="appointment_manager"),EVIDENCE)
        with pytest.raises(AdminDenied,match="^unauthenticated$"):
            clinic.apply(token,decision)
        with pytest.raises(AdminDenied,match="^not_found$"):
            clinic.apply(clinic.login.login(proof),decision)
        assert clinic.state().status=="pending"
        return
    if mode=="revoke_race":
        applied,revoked=race(lambda:clinic.apply(token,decision),
                             lambda:clinic.authority.revoke("decision",decision.id,hospital,EVIDENCE))
        assert revoked==("ok",None)
        if applied[0]=="ok":
            assert clinic.state().status=="confirmed" and len(system.jobs("clinic_confirmed"))==1
        else:
            assert applied==("denied","revoked")
            assert clinic.state().status=="pending" and not system.jobs("clinic_confirmed")
        return
    if mode=="staff_race":
        other,_,admin=clinic.enroll(role="hospital_admin")
        cancel=clinic.decision(other,action="cancel")
        results=race(lambda:clinic.apply(token,decision),lambda:clinic.apply(admin,cancel))
        assert sorted(kind for kind,_ in results)==["denied","ok"]
        assert [value for kind,value in results if kind=="denied"]==["stale_revision"]
        winner=[value for kind,value in results if kind=="ok"][0]
        assert clinic.state().status==winner["status"] and winner["status"] in ("confirmed","cancelled")
        assert len(system.jobs("clinic_confirmed"))==(winner["status"]=="confirmed")
        return
    if mode=="patient_cancel_race":
        staff,patient=race(lambda:clinic.apply(token,decision),
                           lambda:system.lifecycle.service.mutate(clinic.manage,clinic.appointment.id,CANCEL,new_key()))
        assert patient[0]=="ok" or staff[0]=="ok"
        if staff[0]!="ok":
            assert staff==("denied","stale_revision")
        assert clinic.state().status==("cancelled" if patient[0]=="ok" else "confirmed")
        assert len(system.jobs("clinic_confirmed"))==(staff[0]=="ok")
        assert all(job.invalidated_at is not None for job in system.jobs() if job.kind.startswith("reminder"))
        return
    target=system.booking.intervals[1].start_utc+timedelta(days=7)
    staff,patient=race(lambda:clinic.apply(token,decision),
                       lambda:system.lifecycle.service.mutate(
                           clinic.manage,clinic.appointment.id,Mutation(action="reschedule",new_slot_start=target),new_key()))
    assert patient[0]=="ok" or staff[0]=="ok"
    if staff[0]!="ok":
        assert staff==("denied","stale_revision")
    with engine.begin() as owner:
        active=owner.execute(text("""
            SELECT id,status FROM roghyar.appointments WHERE doctor_id=:doctor AND status IN ('pending','confirmed')
        """),{"doctor":clinic.appointment.doctor_id}).all()
    if patient[0]=="ok":
        assert clinic.state().status=="rescheduled"
        assert [row.status for row in active if row.id==patient[1].successor.id]==["pending"]
    else:
        assert clinic.state().status=="confirmed"
        assert clinic.appointment.id in {row.id for row in active}


def test_bk06_private_http_clinic_mutation(notifications, administration):
    clinic=Clinic(notifications,administration)
    login=clinic.login
    subject,proof,_=clinic.enroll(role="appointment_manager")
    _,auditor_proof,_=clinic.enroll(role="auditor")
    decision=clinic.decision(subject)
    private=create_app(production=False)
    private.include_router(private_admin_router(login,clinic.service,origin=ORIGIN,clinic=clinic.ops))
    client=TestClient(private,base_url=ORIGIN)

    def session(value):
        response=client.post("/admin/session",json={"proof":value},headers={"Origin":ORIGIN})
        return {"Origin":ORIGIN,"Authorization":"Bearer "+response.json()["token"]}

    headers=session(proof)
    path=f"/admin/appointments/{clinic.appointment.id}"
    assert client.patch(path,json={"decision":str(decision.id)},headers=headers).status_code==422
    assert client.patch(path,json={"decision":str(decision.id),"status":"confirmed"},
                        headers=headers|{"Idempotency-Key":new_key()}).status_code==422
    assert client.patch(path,json={"decision":str(decision.id)},
                        headers=session(auditor_proof)|{"Idempotency-Key":new_key()}).status_code==403
    key=new_key()
    first=client.patch(path,json={"decision":str(decision.id)},headers=headers|{"Idempotency-Key":key})
    assert first.status_code==200 and first.headers["cache-control"]=="no-store"
    assert first.json()["status"]=="confirmed" and first.json()["notification_status"]=="unavailable"
    assert client.patch(path,json={"decision":str(decision.id)},headers=headers|{"Idempotency-Key":key}).json()==first.json()
    assert client.patch(path,json={"decision":str(decision.id)},
                        headers=headers|{"Idempotency-Key":new_key()}).status_code==409
    cancel=clinic.decision(subject,action="cancel")
    clinic.authority.revoke("decision",cancel.id,clinic.appointment.hospital_id,EVIDENCE)
    assert client.patch(path,json={"decision":str(cancel.id)},
                        headers=headers|{"Idempotency-Key":new_key()}).status_code==409
    assert client.patch(f"/admin/appointments/{uuid4()}",json={"decision":str(cancel.id)},
                        headers=headers|{"Idempotency-Key":new_key()}).status_code==404
    trail={row["action"] for row in clinic.service.page(login.login(auditor_proof),Page(section="audit"))["records"]}
    assert "clinic_confirmed" in trail


def test_bk06_reminder_handoff_after_clinic_confirmation(notifications, administration):
    clinic=Clinic(notifications,administration)
    system=notifications
    subject,_,token=clinic.enroll(role="appointment_manager")
    worker=system.worker()
    handoff=ReminderHandoff(worker)
    approval=system.proof(clinic.appointment)
    with pytest.raises(AdminDenied,match="^not_found$"):
        handoff.after_confirmation(uuid4(),approval)
    event=clinic.apply(token,clinic.decision(subject))["event_id"]
    with pytest.raises(AdminDenied,match="^not_found$"):
        handoff.after_confirmation(event,approval.model_copy(update={"appointment":uuid4()}))
    assert handoff.after_confirmation(event,approval)==2
    assert handoff.after_confirmation(event,approval)==0  # Replay creates no duplicate reminder intent.
    reminders=[job for job in system.jobs() if job.kind.startswith("reminder")]
    assert {job.run_at for job in reminders}=={clinic.appointment.slot_start-timedelta(hours=24),
                                               clinic.appointment.slot_start-timedelta(hours=2)}
    assert all(job.state=="scheduled" for job in reminders)
    clinic.apply(token,clinic.decision(subject,action="cancel"))
    reminders=[job for job in system.jobs() if job.kind.startswith("reminder")]
    assert reminders and all(job.invalidated_at is not None and job.state=="cancelled" for job in reminders)
    assert len(system.jobs("cancelled"))==1
    # The historical confirmation event cannot re-authorize reminders for a cancelled appointment.
    assert handoff.after_confirmation(event,approval)==0
    assert not system.providers["sms"].calls


@pytest.mark.parametrize("case",["complete","no_show","pending","future"])
def test_bk06_attendance_transitions(case, administration, doctors):
    first,_,service,_,_,_,enroll,connections=administration
    subject,_,token=enroll(role="appointment_manager")
    reviewer,key=uuid4(),Ed25519PrivateKey.generate()
    now=datetime.now(UTC)
    authority=ClinicAuthority(connections["staff_provisioner"],{reviewer:ProvisioningAuthority(
        key.public_key(),frozenset({first.hospital_id}),now-timedelta(minutes=1),now+timedelta(hours=1))},None)
    start=now+(timedelta(days=2) if case=="future" else -timedelta(hours=3))
    appointment=doctors.appointment(first,start,start+timedelta(minutes=20),"pending" if case=="pending" else "confirmed")
    with engine.begin() as owner:
        changed=owner.scalar(text("SELECT status_changed_at FROM roghyar.appointments WHERE id=:id"),{"id":appointment})
    action="no_show" if case=="no_show" else "complete"
    body=ClinicDecision(id=uuid4(),actor=subject,hospital=first.hospital_id,revision=1,appointment=appointment,
                        expected_change=changed,slot_start=start,slot_end=start+timedelta(minutes=20),action=action,
                        expiry=now+timedelta(minutes=10),basis=sha256(EVIDENCE).hexdigest(),approver=reviewer,
                        signature="0"*128)
    body=body.model_copy(update={"signature":key.sign(body.signed_bytes()).hex()})
    authority.record(body,EVIDENCE)
    ops=ClinicOperations(service)
    if case in ("pending","future"):
        with pytest.raises(AdminDenied,match="^invalid_transition$"):
            ops.apply(token,appointment,body.id,uuid4().hex)
        return
    result=ops.apply(token,appointment,body.id,uuid4().hex)
    assert result["status"]==("no_show" if case=="no_show" else "completed")
    assert result["provider_ack_status"]=="unavailable"
    with engine.begin() as owner:
        assert owner.scalar(text("SELECT status FROM roghyar.appointments WHERE id=:id"),{"id":appointment})==result["status"]


ROLES = ("hospital_admin","appointment_manager","schedule_manager","provider_editor","auditor")
READS = {"doctors":set(ROLES),"schedules":set(ROLES),"proposals":set(ROLES),
         "appointments":{"hospital_admin","appointment_manager","auditor"},"audit":{"hospital_admin","auditor"}}
REQUESTS = {"doctor_correction":{"hospital_admin","provider_editor"},"schedule_withdrawal":{"hospital_admin","schedule_manager"}}
DECISIONS = {"hospital_admin","appointment_manager"}


@pytest.mark.parametrize("role",ROLES)
def test_bk06_role_security_matrix(role, administration):
    first,second,service,login,_,_,enroll,_=administration
    _,proof,token=enroll(role=role)
    _,_,remote=enroll(role=role,hospital=second.hospital_id)
    private=create_app(production=False)
    private.include_router(private_admin_router(login,service,origin=ORIGIN,clinic=ClinicOperations(service)))
    client=TestClient(private,base_url=ORIGIN)
    headers={"Origin":ORIGIN,"Authorization":"Bearer "+client.post(
        "/admin/session",json={"proof":proof},headers={"Origin":ORIGIN}).json()["token"]}
    for section,allowed in READS.items():
        response=client.get(f"/admin/{section}",headers=headers)
        assert response.status_code==(200 if role in allowed else 403), section
        if role in allowed:
            assert response.json()["facility"]==str(first.hospital_id) and response.json()["role"]==role
            # Facility comes from the persisted membership, never from client input.
            assert client.get(f"/admin/{section}?facility={second.hospital_id}",headers=headers).status_code==422
            remote_rows=service.page(remote,Page(section=section))["records"]
            assert first.doctor_id not in {row.get("id") for row in remote_rows}|{row.get("doctor_id") for row in remote_rows}
    for action,allowed in REQUESTS.items():
        body={"target":str(first.doctor_id),"action":action,"evidence":"c"*64,"expected_revision":first.revision}
        kind="doctors" if action.startswith("doctor_") else "schedules"
        response=client.post(f"/admin/{kind}/proposals",json=body,headers=headers|{"Idempotency-Key":new_key()})
        assert response.status_code==(202 if role in allowed else 403), action
        wrong="schedules" if kind=="doctors" else "doctors"
        assert client.post(f"/admin/{wrong}/proposals",json=body,
                           headers=headers|{"Idempotency-Key":new_key()}).status_code==422
        with pytest.raises(AdminDenied,match="^(not_found|forbidden)$"):
            service.propose(remote,Proposal.model_validate_json(canonical_json(body)),new_key())
    response=client.patch(f"/admin/appointments/{uuid4()}",json={"decision":str(uuid4())},
                          headers=headers|{"Idempotency-Key":new_key()})
    assert response.status_code==(404 if role in DECISIONS else 403)
    for origin in ("https://attacker.example.invalid","null"):
        assert client.get("/admin/doctors",headers=headers|{"Origin":origin}).status_code==403
    assert client.get("/admin/doctors",headers={"Origin":ORIGIN,"Authorization":"Bearer staff1."+"b"*43}).status_code==401
    assert client.get("/admin/patients",headers=headers).status_code in (404,422)
    with service.authenticate(token) as (db,_):
        for statement in ("SELECT phone_ciphertext FROM roghyar.patients","SELECT * FROM roghyar.otp_sessions",
                          "SELECT * FROM roghyar.staff_clinic_approvals","SELECT * FROM roghyar.notification_outbox",
                          "INSERT INTO roghyar.staff_proposal_outcomes(proposal,hospital,outcome,doctor_id,reason) "
                          "VALUES(gen_random_uuid(),gen_random_uuid(),'declined',gen_random_uuid(),'duplicate')",
                          "INSERT INTO roghyar.staff_clinic_revocations(kind,subject,hospital,evidence_digest) "
                          "VALUES('approver',gen_random_uuid(),gen_random_uuid(),repeat('a',64))",
                          "UPDATE roghyar.staff_memberships SET role='hospital_admin'",
                          "UPDATE roghyar.staff_audit SET target=gen_random_uuid()"):
            with pytest.raises(DBAPIError),db.begin_nested():
                db.execute(text(statement))
    assert client.delete("/admin/session",headers=headers).status_code==200
    assert client.get("/admin/doctors",headers=headers).status_code==401


def canonical_json(value):
    from roghyar.red_flags import canonical
    return canonical(value)


def percentile(samples, fraction):
    ordered=sorted(samples)
    return ordered[min(len(ordered)-1,round(fraction*(len(ordered)-1)))]


def test_bk06_synthetic_admin_benchmark(administration, doctors):
    from time import perf_counter

    first,_,service,_,_,_,enroll,connections=administration
    subject,_,admin=enroll()
    _,_,editor=enroll(role="provider_editor")
    base=datetime.now(UTC).replace(minute=0,second=0,microsecond=0)-timedelta(days=20)
    for index in range(240):
        start=base+timedelta(minutes=30*index)
        doctors.appointment(first,start,start+timedelta(minutes=20),"cancelled" if index%3 else "confirmed")
    for _ in range(40):
        service.propose(editor,Proposal(target=first.doctor_id,action="doctor_correction",
            expected_revision=first.revision,evidence=sha256(urandom(8)).hexdigest()),new_key())
    timings={}
    for section in ("appointments","audit","proposals","doctors"):
        samples=[]
        for _ in range(25):
            began=perf_counter()
            assert service.page(admin,Page(section=section,limit=50))["records"]
            samples.append((perf_counter()-began)*1000)
        timings[section]=samples
    reviewer,key=uuid4(),Ed25519PrivateKey.generate()
    now=datetime.now(UTC)
    authority=ClinicAuthority(connections["staff_provisioner"],{reviewer:ProvisioningAuthority(
        key.public_key(),frozenset({first.hospital_id}),now-timedelta(minutes=1),now+timedelta(hours=1))},None)
    ops,samples=ClinicOperations(service),[]
    with engine.begin() as owner:
        visits=owner.execute(text("""
            SELECT id,slot_start,slot_end,status_changed_at FROM roghyar.appointments
            WHERE doctor_id=:doctor AND status='confirmed' AND slot_end<now() ORDER BY slot_start LIMIT 20
        """),{"doctor":first.doctor_id}).all()
    assert len(visits)==20
    for visit in visits:
        body=ClinicDecision(id=uuid4(),actor=subject,hospital=first.hospital_id,revision=1,appointment=visit.id,
            expected_change=visit.status_changed_at,slot_start=visit.slot_start,slot_end=visit.slot_end,
            action="complete",expiry=datetime.now(UTC)+timedelta(minutes=10),basis=sha256(EVIDENCE).hexdigest(),
            approver=reviewer,signature="0"*128)
        body=body.model_copy(update={"signature":key.sign(body.signed_bytes()).hex()})
        authority.record(body,EVIDENCE)
        began=perf_counter()
        assert ops.apply(admin,visit.id,body.id,uuid4().hex)["status"]=="completed"
        samples.append((perf_counter()-began)*1000)
    timings["clinic_transition"]=samples
    for name,values in timings.items():
        print(f"BK-06 synthetic benchmark {name}: n={len(values)} p50={percentile(values,.5):.3f}ms "
              f"p95={percentile(values,.95):.3f}ms (disposable CI PostgreSQL, not production load)")
        # A generous ceiling catches pathological plans without pretending to be a load test.
        assert percentile(values,.95)<1500
