"""Локальная схема МИС. Внешние идентификаторы не являются FK между БД."""
from uuid import uuid4

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey,
                        ForeignKeyConstraint, Index, Integer, MetaData, String,
                        Text, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    })


def pk():
    return Column(UUID(as_uuid=True), primary_key=True, default=uuid4)


def ref(table, *, nullable=False, primary_key=False):
    return Column(UUID(as_uuid=True), ForeignKey(f"{table}.id"),
                  nullable=nullable, primary_key=primary_key)


def dt(*, nullable=False, default=False):
    return Column(DateTime(timezone=True), nullable=nullable,
                  server_default=func.now() if default else None)


def enum(column, *values):
    return CheckConstraint(f"{column} IN ({','.join(repr(x) for x in values)})",
                           name=f"{column}_values")


class Organization(Base):
    __tablename__ = "organization"
    id = pk()
    external_code = Column(String(100), nullable=False, unique=True)
    name = Column(String(200), nullable=False)
    is_local = Column(Boolean, nullable=False, default=False)


class Patient(Base):
    __tablename__ = "patient"
    id = pk()
    organization_id = ref("organization")
    reference = Column(String(128), nullable=False)
    display_name = Column(String(160), nullable=False)
    __table_args__ = (
        UniqueConstraint("organization_id", "reference"),
        UniqueConstraint("id", "organization_id", name="uq_patient_id_org"),
    )


class Practitioner(Base):
    __tablename__ = "practitioner"
    id = pk()
    organization_id = ref("organization")
    reference = Column(String(128), nullable=False)
    display_name = Column(String(160), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    __table_args__ = (
        UniqueConstraint("organization_id", "reference"),
        UniqueConstraint("id", "organization_id", name="uq_practitioner_id_org"),
    )


class Service(Base):
    __tablename__ = "service"
    id = pk()
    organization_id = ref("organization")
    code = Column(String(100), nullable=False)
    name = Column(String(200), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    __table_args__ = (
        UniqueConstraint("organization_id", "code"),
        UniqueConstraint("id", "organization_id", name="uq_service_id_org"),
    )


class PartnerAgreement(Base):
    __tablename__ = "partner_agreement"
    id = pk()
    sender_org_id = ref("organization")
    receiver_org_id = ref("organization")
    status = Column(String(16), nullable=False)
    valid_from = dt()
    valid_until = dt(nullable=True)
    __table_args__ = (
        enum("status", "DRAFT", "ACTIVE", "REVOKED"),
        CheckConstraint("sender_org_id <> receiver_org_id", name="different_orgs"),
        CheckConstraint("valid_until IS NULL OR valid_from < valid_until", name="valid_period"),
        UniqueConstraint("id", "receiver_org_id", name="uq_agreement_id_receiver"),
        Index("ix_partner_agreement_search", "receiver_org_id", "sender_org_id", "status", "valid_from"),
    )


class AgreementService(Base):
    __tablename__ = "agreement_service"
    agreement_id = ref("partner_agreement", primary_key=True)
    service_id = ref("service", primary_key=True)
    receiver_org_id = ref("organization")
    __table_args__ = (
        ForeignKeyConstraint(["agreement_id", "receiver_org_id"],
                             ["partner_agreement.id", "partner_agreement.receiver_org_id"],
                             name="fk_agreement_service_agreement_receiver"),
        ForeignKeyConstraint(["service_id", "receiver_org_id"],
                             ["service.id", "service.organization_id"],
                             name="fk_agreement_service_service_receiver"),
    )


class ScheduleSlot(Base):
    __tablename__ = "schedule_slot"
    id = pk()
    organization_id = ref("organization")
    service_id = ref("service")
    practitioner_id = ref("practitioner")
    starts_at = dt()
    ends_at = dt()
    capacity = Column(Integer, nullable=False)
    status = Column(String(12), nullable=False, default="OPEN")
    partner_access = Column(String(16), nullable=False, default="NONE")
    __table_args__ = (
        enum("status", "OPEN", "CLOSED"), enum("partner_access", "NONE", "ALL_AGREED", "ALLOWLIST"),
        CheckConstraint("starts_at < ends_at", name="valid_period"),
        CheckConstraint("capacity > 0", name="positive_capacity"),
        ForeignKeyConstraint(["service_id", "organization_id"], ["service.id", "service.organization_id"],
                             name="fk_slot_service_org"),
        ForeignKeyConstraint(["practitioner_id", "organization_id"], ["practitioner.id", "practitioner.organization_id"],
                             name="fk_slot_practitioner_org"),
        UniqueConstraint("id", "organization_id", name="uq_slot_id_org"),
        Index("ix_schedule_slot_search", "service_id", "starts_at"),
    )


class SlotPartner(Base):
    __tablename__ = "slot_partner"
    slot_id = ref("schedule_slot", primary_key=True)
    organization_id = ref("organization", primary_key=True)


class PatientMapping(Base):
    """Тестовая таблица соответствия внешней ссылки конкретному пациенту B."""
    __tablename__ = "patient_mapping"
    source_org_id = ref("organization", primary_key=True)
    target_org_id = ref("organization", primary_key=True)
    external_ref = Column(String(128), primary_key=True)
    patient_id = ref("patient")
    __table_args__ = (
        ForeignKeyConstraint(["patient_id", "target_org_id"], ["patient.id", "patient.organization_id"],
                             name="fk_patient_mapping_patient_org"),
    )


class ServiceMapping(Base):
    __tablename__ = "service_mapping"
    sender_service_id = ref("service", primary_key=True)
    target_org_id = ref("organization", primary_key=True)
    external_code = Column(String(100), nullable=False)
    external_service_id = Column(UUID(as_uuid=True), nullable=True)


class InboundReferral(Base):
    __tablename__ = "inbound_referral"
    id = pk()
    sender_org_id = ref("organization")
    receiver_org_id = ref("organization")
    external_referral_id = Column(UUID(as_uuid=True), nullable=False)
    patient_id = ref("patient")
    sender_patient_ref = Column(String(128), nullable=False)
    sender_doctor_ref = Column(String(128), nullable=False)
    __table_args__ = (
        UniqueConstraint("sender_org_id", "receiver_org_id", "external_referral_id"),
        UniqueConstraint("id", "receiver_org_id", name="uq_inbound_id_receiver"),
        ForeignKeyConstraint(["patient_id", "receiver_org_id"], ["patient.id", "patient.organization_id"],
                             name="fk_inbound_patient_receiver"),
    )


class Appointment(Base):
    __tablename__ = "appointment"
    id = pk()
    provider_org_id = ref("organization")
    inbound_referral_id = ref("inbound_referral", nullable=True)
    patient_id = ref("patient")
    slot_id = ref("schedule_slot")
    agreement_id = ref("partner_agreement", nullable=True)
    referral_snapshot = Column(JSONB(none_as_null=True), nullable=True)
    status = Column(String(16), nullable=False, default="BOOKED")
    revision = Column(Integer, nullable=False, default=1)
    created_at = dt(default=True)
    cancelled_at = dt(nullable=True)
    cancel_reason = Column(String(1000), nullable=True)
    __table_args__ = (
        enum("status", "BOOKED", "COMPLETED", "CANCELLED", "NO_SHOW"),
        CheckConstraint("revision >= 1", name="positive_revision"),
        CheckConstraint("(inbound_referral_id IS NULL AND agreement_id IS NULL AND referral_snapshot IS NULL) "
                        "OR (inbound_referral_id IS NOT NULL AND agreement_id IS NOT NULL AND referral_snapshot IS NOT NULL)",
                        name="partner_fields"),
        CheckConstraint("(status = 'CANCELLED' AND cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL) "
                        "OR (status <> 'CANCELLED' AND cancelled_at IS NULL AND cancel_reason IS NULL)", name="cancel_fields"),
        ForeignKeyConstraint(["slot_id", "provider_org_id"], ["schedule_slot.id", "schedule_slot.organization_id"],
                             name="fk_appointment_slot_org"),
        ForeignKeyConstraint(["patient_id", "provider_org_id"], ["patient.id", "patient.organization_id"],
                             name="fk_appointment_patient_org"),
        ForeignKeyConstraint(["inbound_referral_id", "provider_org_id"], ["inbound_referral.id", "inbound_referral.receiver_org_id"],
                             name="fk_appointment_inbound_org"),
        ForeignKeyConstraint(["agreement_id", "provider_org_id"], ["partner_agreement.id", "partner_agreement.receiver_org_id"],
                             name="fk_appointment_agreement_org"),
        Index("uq_appointment_active_inbound", "inbound_referral_id", unique=True,
              postgresql_where=text("status = 'BOOKED' AND inbound_referral_id IS NOT NULL")),
        Index("ix_appointment_slot_status", "slot_id", "status"),
    )


class ConclusionVersion(Base):
    __tablename__ = "conclusion_version"
    appointment_id = ref("appointment", primary_key=True)
    version = Column(Integer, primary_key=True)
    author_id = ref("practitioner")
    # Содержимое хранится в локальной БД, отдельно от событий и аудита.
    document_text = Column(Text, nullable=False)
    change_reason = Column(String(1000), nullable=True)
    created_at = dt(default=True)
    __table_args__ = (CheckConstraint("version >= 1", name="positive_version"),)


class CommandInbox(Base):
    __tablename__ = "command_inbox"
    sender_org_id = ref("organization", primary_key=True)
    command_key = Column(UUID(as_uuid=True), primary_key=True)
    receiver_org_id = ref("organization")
    command_type = Column(String(12), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    request_payload = Column(JSONB(none_as_null=True), nullable=False)
    status = Column(String(16), nullable=False)
    appointment_id = ref("appointment", nullable=True)
    outcome = Column(JSONB(none_as_null=True), nullable=True)
    received_at = dt(default=True)
    updated_at = dt(default=True)
    __table_args__ = (
        enum("command_type", "BOOK", "CANCEL"), enum("status", "PROCESSING", "SUCCEEDED", "REJECTED"),
        CheckConstraint("(status = 'PROCESSING' AND outcome IS NULL) OR "
                        "(status <> 'PROCESSING' AND outcome IS NOT NULL)", name="outcome_consistency"),
    )


class OutboxEvent(Base):
    __tablename__ = "outbox_event"
    id = pk()
    appointment_id = ref("appointment")
    target_org_id = ref("organization")
    appointment_revision = Column(Integer, nullable=False)
    event_type = Column(String(32), nullable=False)
    payload = Column(JSONB(none_as_null=True), nullable=False)
    delivery_status = Column(String(12), nullable=False, default="PENDING")
    next_attempt_at = dt(default=True)
    acknowledged_at = dt(nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    __table_args__ = (
        UniqueConstraint("appointment_id", "appointment_revision"),
        enum("delivery_status", "PENDING", "ACKED"),
        CheckConstraint("appointment_revision >= 1 AND attempts >= 0", name="positive_revision"),
        Index("ix_outbox_delivery", "delivery_status", "next_attempt_at"),
    )


class Referral(Base):
    __tablename__ = "referral"
    id = pk()
    sender_org_id = ref("organization")
    patient_id = ref("patient")
    author_id = ref("practitioner")
    service_id = ref("service")
    reason = Column(String(4000), nullable=False)
    status = Column(String(20), nullable=False, default="DRAFT")
    revision = Column(Integer, nullable=False, default=1)
    created_at = dt(default=True)
    updated_at = dt(default=True)
    __table_args__ = (
        enum("status", "DRAFT", "AWAITING_BOOKING", "BOOKING_PENDING", "SCHEDULED", "CONSULTED", "CLOSED", "CANCELLED"),
        CheckConstraint("revision >= 1", name="positive_revision"),
        ForeignKeyConstraint(["patient_id", "sender_org_id"], ["patient.id", "patient.organization_id"],
                             name="fk_referral_patient_org"),
        ForeignKeyConstraint(["author_id", "sender_org_id"], ["practitioner.id", "practitioner.organization_id"],
                             name="fk_referral_author_org"),
        ForeignKeyConstraint(["service_id", "sender_org_id"], ["service.id", "service.organization_id"],
                             name="fk_referral_service_org"),
        Index("ix_referral_org_author", "sender_org_id", "author_id"),
    )


class RemoteAppointment(Base):
    __tablename__ = "remote_appointment"
    id = pk()
    referral_id = ref("referral")
    receiver_org_id = ref("organization")
    external_appointment_id = Column(UUID(as_uuid=True), nullable=False)
    external_slot_id = Column(UUID(as_uuid=True), nullable=False)
    external_service_id = Column(UUID(as_uuid=True), nullable=False)
    starts_at = dt()
    ends_at = dt()
    status = Column(String(16), nullable=False)
    last_revision = Column(Integer, nullable=False)
    latest_conclusion_version = Column(Integer, nullable=False, default=0)
    cancel_reason = Column(String(1000), nullable=True)
    __table_args__ = (
        UniqueConstraint("receiver_org_id", "external_appointment_id"),
        enum("status", "BOOKED", "COMPLETED", "CANCELLED", "NO_SHOW"),
        CheckConstraint("last_revision >= 1 AND latest_conclusion_version >= 0", name="revision"),
        Index("uq_remote_appointment_active", "referral_id", unique=True, postgresql_where=text("status = 'BOOKED'")),
    )


class OutboundCommand(Base):
    __tablename__ = "outbound_command"
    command_key = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    referral_id = ref("referral")
    target_org_id = ref("organization")
    appointment_projection_id = ref("remote_appointment", nullable=True)
    command_type = Column(String(12), nullable=False)
    intent = Column(String(20), nullable=False)
    request_payload = Column(JSONB(none_as_null=True), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    status = Column(String(12), nullable=False)
    outcome = Column(JSONB(none_as_null=True), nullable=True)
    created_at = dt(default=True)
    updated_at = dt(default=True)
    next_attempt_at = dt(default=True)
    __table_args__ = (
        enum("command_type", "BOOK", "CANCEL"), enum("intent", "BOOK", "CANCEL_BOOKING", "CANCEL_REFERRAL"),
        enum("status", "PENDING", "SUCCEEDED", "REJECTED"),
        CheckConstraint("(command_type = 'BOOK' AND intent = 'BOOK' AND appointment_projection_id IS NULL) "
                        "OR (command_type = 'CANCEL' AND intent IN ('CANCEL_BOOKING','CANCEL_REFERRAL') "
                        "AND appointment_projection_id IS NOT NULL)", name="intent_consistency"),
        Index("uq_outbound_pending", "referral_id", unique=True, postgresql_where=text("status = 'PENDING'")),
        Index("ix_outbound_retry", "status", "next_attempt_at"),
    )


class RemoteConclusion(Base):
    __tablename__ = "remote_conclusion"
    remote_appointment_id = ref("remote_appointment", primary_key=True)
    version = Column(Integer, primary_key=True)
    document_text = Column(Text, nullable=False)
    author_ref = Column(String(128), nullable=False)
    created_at = dt()
    change_reason = Column(String(1000), nullable=True)
    received_at = dt(default=True)
    __table_args__ = (CheckConstraint("version >= 1", name="positive_version"),)


class EventInbox(Base):
    __tablename__ = "event_inbox"
    source_org_id = ref("organization", primary_key=True)
    event_id = Column(UUID(as_uuid=True), primary_key=True)
    referral_id = ref("referral")
    external_appointment_id = Column(UUID(as_uuid=True), nullable=False)
    appointment_revision = Column(Integer, nullable=False)
    event_type = Column(String(32), nullable=False)
    payload = Column(JSONB(none_as_null=True), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    status = Column(String(12), nullable=False)
    received_at = dt(default=True)
    next_attempt_at = dt(default=True)
    __table_args__ = (
        enum("status", "PENDING", "APPLIED", "IGNORED"),
        CheckConstraint("appointment_revision >= 1", name="positive_revision"),
        Index("ix_event_inbox_revision", "referral_id", "source_org_id", "external_appointment_id", "appointment_revision"),
        Index("ix_event_inbox_retry", "status", "next_attempt_at"),
    )


class AuditEvent(Base):
    __tablename__ = "audit_event"
    id = pk()
    occurred_at = dt(default=True)
    actor_ref = Column(String(128), nullable=False)
    actor_org_id = ref("organization")
    scope_org_id = ref("organization")
    action = Column(String(64), nullable=False)
    object_type = Column(String(64), nullable=False)
    object_id = Column(String(128), nullable=True)
    outcome = Column(String(64), nullable=False)
    correlation_id = Column(UUID(as_uuid=True), nullable=False)
    __table_args__ = (Index("ix_audit_org_time", "scope_org_id", "occurred_at"),)


class LocalUser(Base):
    __tablename__ = "local_user"
    id = pk()
    org_id = ref("organization")
    practitioner_id = ref("practitioner", nullable=True)
    login = Column(String(80), nullable=False, unique=True)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(16), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    __table_args__ = (
        enum("role", "DOCTOR", "RECEIVER", "SCHEDULER", "ADMIN", "AUDITOR"),
        CheckConstraint("(role IN ('DOCTOR','RECEIVER') AND practitioner_id IS NOT NULL) OR "
                        "(role NOT IN ('DOCTOR','RECEIVER') AND practitioner_id IS NULL)", name="role_practitioner"),
        ForeignKeyConstraint(["practitioner_id", "org_id"], ["practitioner.id", "practitioner.organization_id"],
                             name="fk_user_practitioner_org"),
    )


class LocalSession(Base):
    __tablename__ = "local_session"
    token_hash = Column(String(64), primary_key=True)
    csrf_hash = Column(String(64), nullable=False)
    user_id = ref("local_user")
    expires_at = dt()
    __table_args__ = (Index("ix_local_session_expiry", "expires_at"),)


class IntegrationCredential(Base):
    __tablename__ = "integration_credential"
    id = pk()
    source_org_id = ref("organization")
    target_org_id = ref("organization")
    token_hash = Column(String(64), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    __table_args__ = (UniqueConstraint("source_org_id", "target_org_id"), UniqueConstraint("token_hash", "target_org_id"))


class DemoSeed(Base):
    __tablename__ = "demo_seed"
    name = Column(String(32), primary_key=True)
    applied_at = dt(default=True)
