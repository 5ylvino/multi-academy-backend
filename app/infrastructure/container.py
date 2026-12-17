"""Composition root: builds adapters once per process and wires them into use cases.

Presentation code depends on this module only, never on concrete adapters.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, TypeVar

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain.identity.roles import Realm
from app.domain.identity.user import LoginPolicy
from app.infrastructure.cache.redis_cache import RedisCache, RedisRateLimiter, create_redis
from app.infrastructure.clock import SystemClock
from app.infrastructure.config.settings import Environment, Settings
from app.infrastructure.documents.pdf import ReportLabRenderer
from app.infrastructure.messaging.outbox_relay import Handler, OutboxRelay
from app.infrastructure.persistence.schema_version import applied_revision, schema_status
from app.infrastructure.persistence.sqlalchemy.engine import create_engine, create_session_factory
from app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWorkFactory
from app.infrastructure.providers.ai.anthropic_tutor import (
    AnthropicTutorModel,
    DisabledTutorModel,
)
from app.infrastructure.providers.email.senders import LogEmailSender, SmtpEmailSender
from app.infrastructure.providers.payments.paystack import PaystackGateway
from app.infrastructure.providers.payments.registry import GatewayRegistry
from app.infrastructure.providers.push.expo import ExpoPushSender, NoPushSender
from app.infrastructure.providers.video.youtube import NoVideoSearch, YouTubeSearch
from app.infrastructure.security.passwords import Argon2PasswordHasher
from app.infrastructure.security.secret_box import AesGcmSecretBox, decode_key
from app.infrastructure.security.secrets import CryptoSecretGenerator, HmacSecretHasher
from app.infrastructure.security.tokens import JwtTokenService, generate_private_key_pem
from app.infrastructure.security.update_signatures import CertificateSignatureVerifier
from app.infrastructure.spreadsheets import OpenpyxlSpreadsheets
from app.infrastructure.storage.local import LocalObjectStore
from app.infrastructure.storage.s3 import S3ObjectStore
from app.use_cases.academics.choices import SubjectChoices
from app.use_cases.academics.grade_levels import GradeLevels
from app.use_cases.academics.promotion import Promotions
from app.use_cases.academics.sections import Sections
from app.use_cases.academics.structure import AcademicCalendar, ClassesAndSubjects, Enrolments
from app.use_cases.app_updates.updates import AppUpdates
from app.use_cases.assessment.conduct import Conduct
from app.use_cases.assessment.gradebook import Gradebook
from app.use_cases.assessment.notifications import SendReportCardEmails
from app.use_cases.assessment.results import Results
from app.use_cases.assessment.setup import AssessmentSetup
from app.use_cases.attendance.registers import StudentRegisters
from app.use_cases.attendance.staff import StaffAttendance
from app.use_cases.audit.trail import AuditTrail
from app.use_cases.cbt.bank import QuestionBank
from app.use_cases.cbt.exams import CbtExams
from app.use_cases.cbt.taking import CbtTaking
from app.use_cases.communication.alerts import SendUrgentAnnouncement
from app.use_cases.communication.announcements import Announcements
from app.use_cases.communication.conversations import Conversations
from app.use_cases.communication.push import (
    PushDevices,
    PushMaintenance,
    SendAnnouncementPush,
    SendNotificationPushes,
)
from app.use_cases.consent.slips import ConsentSlips
from app.use_cases.documents.letterhead import Letterheads
from app.use_cases.documents.rendering import RenderDocument
from app.use_cases.documents.service import Documents
from app.use_cases.enquiries.enquiries import (
    EnquiryCounts,
    GetEnquiry,
    ListEnquiries,
    SubmitEnquiry,
    UpdateEnquiry,
)
from app.use_cases.enquiries.notifications import SendEnquiryEmails
from app.use_cases.external_exams.service import ExternalExams
from app.use_cases.finance.billing import Billing
from app.use_cases.finance.catalog import FinanceCatalog
from app.use_cases.finance.late_fees import LateFees
from app.use_cases.finance.online import OnlinePayments
from app.use_cases.finance.payments import Payments
from app.use_cases.finance.plans import FeePlans
from app.use_cases.finance.proofs import PaymentProofs
from app.use_cases.finance.spending import Spending
from app.use_cases.finance.statements import Statements
from app.use_cases.identity.account import AccountSecurity, PasswordResets
from app.use_cases.identity.admission import AdmissionNumbers
from app.use_cases.identity.create_platform_user import CreatePlatformUser
from app.use_cases.identity.get_current_user import GetCurrentUser
from app.use_cases.identity.guardians import Guardians
from app.use_cases.identity.manage_school_users import (
    AcceptInvite,
    InviteSchoolUser,
    ListSchoolUsers,
    LookUpSchoolUsers,
    PreviewInvite,
)
from app.use_cases.identity.mfa import (
    ConfirmMfaEnrolment,
    ConfirmMfaSetup,
    DisableMfa,
    FindPlatformUserId,
    MfaChallenges,
    MfaUseCase,
    RegenerateRecoveryCodes,
    ResetMfa,
    StartMfaEnrolment,
    StartMfaSetup,
    VerifyMfaSignIn,
)
from app.use_cases.identity.notifications import (
    SendInviteEmail,
    SendPasswordChangedEmail,
    SendPasswordResetEmail,
)
from app.use_cases.identity.people import PeopleRecords
from app.use_cases.identity.people_import import PeopleImport
from app.use_cases.identity.refresh_session import RefreshSessionUseCase
from app.use_cases.identity.revocations import SessionRevocations
from app.use_cases.identity.session_issuer import SessionIssuer
from app.use_cases.identity.sign_in import SignIn
from app.use_cases.identity.sign_out import SignOut
from app.use_cases.identity.user_lifecycle import SchoolUserLifecycle
from app.use_cases.insights.at_risk import AtRisk
from app.use_cases.insights.comments import CommentDrafts
from app.use_cases.inventory.stock import Inventory
from app.use_cases.library.service import Library
from app.use_cases.migration.importer import LegacyImporter
from app.use_cases.operations.clinic import Clinic
from app.use_cases.operations.gate import Gate
from app.use_cases.operations.hostel import Hostels
from app.use_cases.operations.notifications import SendUrgentClinicEmail
from app.use_cases.operations.transport import Transport
from app.use_cases.payroll.notifications import SendPayslipReadyEmails
from app.use_cases.payroll.runs import Payroll
from app.use_cases.planning.calendar import SchoolCalendar
from app.use_cases.planning.lesson_notes import LessonNotes
from app.use_cases.planning.timetable import Timetables
from app.use_cases.platform.feature_flags import (
    ListFlags,
    ResolveTenantFeatures,
    SetFlagOverride,
    UpsertFlag,
)
from app.use_cases.platform.plans import ListPlans, UpsertPlan
from app.use_cases.portal.dashboards import Dashboards
from app.use_cases.privacy.consents import PrivacyConsents
from app.use_cases.privacy.retention import Retention
from app.use_cases.safeguarding.alerts import SendUrgentConcernAlert
from app.use_cases.safeguarding.cases import Safeguarding
from app.use_cases.seo.seo import (
    CreateSeoPage,
    DeleteSeoPage,
    GetSchoolAppPage,
    GetSeoSettings,
    ListSchoolAppPages,
    UpdateSeoPage,
    UpdateSiteSeo,
)
from app.use_cases.shared.ports import (
    AccessClaims,
    EmailSender,
    GatewayCredentials,
    ObjectStore,
    PushSender,
    TutorModel,
    VideoSearch,
)
from app.use_cases.subscriptions.billing import PlatformBilling, PlatformPaymentConfig
from app.use_cases.subscriptions.notifications import SendPlatformInvoiceEmail
from app.use_cases.tenancy.manage_tenants import (
    ChangeTenantStatus,
    GetTenant,
    GetTenantRuntime,
    ListTenants,
)
from app.use_cases.tenancy.notifications import SendVerificationCodeEmail
from app.use_cases.tenancy.register_school import RegisterSchool
from app.use_cases.tenancy.school_bootstrap import GetSchoolBootstrap
from app.use_cases.tenancy.school_time import TenantSchoolTime
from app.use_cases.tenancy.verify_school_email import ResendVerification, VerifySchoolEmail
from app.use_cases.tutoring.teachers import TeacherTutoring
from app.use_cases.tutoring.tutor import AiTutor
from app.use_cases.tutoring.videos import VideoGuides

_log = structlog.get_logger(__name__)
M = TypeVar("M", bound=MfaUseCase)


@dataclass
class UseCases:
    school_sign_in: SignIn
    platform_sign_in: SignIn
    school_refresh: RefreshSessionUseCase
    platform_refresh: RefreshSessionUseCase
    sign_out: SignOut
    current_user: GetCurrentUser
    create_platform_user: CreatePlatformUser
    register_school: RegisterSchool
    verify_school_email: VerifySchoolEmail
    resend_verification: ResendVerification
    school_bootstrap: GetSchoolBootstrap
    tenant_runtime: GetTenantRuntime
    list_tenants: ListTenants
    get_tenant: GetTenant
    change_tenant_status: ChangeTenantStatus
    list_flags: ListFlags
    upsert_flag: UpsertFlag
    set_flag_override: SetFlagOverride
    tenant_features: ResolveTenantFeatures
    list_plans: ListPlans
    upsert_plan: UpsertPlan
    invite_school_user: InviteSchoolUser
    accept_invite: AcceptInvite
    preview_invite: PreviewInvite
    list_school_users: ListSchoolUsers
    look_up_school_users: LookUpSchoolUsers
    academic_calendar: AcademicCalendar
    classes_and_subjects: ClassesAndSubjects
    enrolments: Enrolments
    sections: Sections
    grade_levels: GradeLevels
    subject_choices: SubjectChoices
    conduct: Conduct
    fee_plans: FeePlans
    late_fees: LateFees
    admission_numbers: AdmissionNumbers
    privacy_consents: PrivacyConsents
    retention: Retention
    external_exams: ExternalExams
    submit_enquiry: SubmitEnquiry
    list_enquiries: ListEnquiries
    enquiry_counts: EnquiryCounts
    get_enquiry: GetEnquiry
    update_enquiry: UpdateEnquiry
    school_app_page: GetSchoolAppPage
    school_app_pages: ListSchoolAppPages
    seo_settings: GetSeoSettings
    update_site_seo: UpdateSiteSeo
    create_seo_page: CreateSeoPage
    update_seo_page: UpdateSeoPage
    delete_seo_page: DeleteSeoPage
    verify_mfa: VerifyMfaSignIn
    start_mfa_enrolment: StartMfaEnrolment
    confirm_mfa_enrolment: ConfirmMfaEnrolment
    regenerate_recovery_codes: RegenerateRecoveryCodes
    reset_platform_mfa: ResetMfa
    school_verify_mfa: VerifyMfaSignIn
    school_start_mfa_enrolment: StartMfaEnrolment
    school_confirm_mfa_enrolment: ConfirmMfaEnrolment
    school_regenerate_recovery_codes: RegenerateRecoveryCodes
    start_mfa_setup: StartMfaSetup
    confirm_mfa_setup: ConfirmMfaSetup
    disable_mfa: DisableMfa
    reset_school_mfa: ResetMfa
    password_resets: PasswordResets
    account_security: AccountSecurity
    revocations: SessionRevocations
    people: PeopleRecords
    people_import: PeopleImport
    school_user_lifecycle: SchoolUserLifecycle
    dashboards: Dashboards
    documents: Documents
    question_bank: QuestionBank
    cbt_exams: CbtExams
    cbt_taking: CbtTaking
    timetables: Timetables
    school_calendar: SchoolCalendar
    lesson_notes: LessonNotes
    promotions: Promotions
    library: Library
    tutor: AiTutor
    video_guides: VideoGuides
    teacher_tutoring: TeacherTutoring
    legacy_importer: LegacyImporter
    at_risk: AtRisk
    comment_drafts: CommentDrafts
    consent_slips: ConsentSlips
    letterheads: Letterheads
    find_platform_user_id: FindPlatformUserId
    student_registers: StudentRegisters
    staff_attendance: StaffAttendance
    finance_catalog: FinanceCatalog
    billing: Billing
    payments: Payments
    statements: Statements
    payment_proofs: PaymentProofs
    guardians: Guardians
    audit_trail: AuditTrail
    online_payments: OnlinePayments
    platform_billing: PlatformBilling
    spending: Spending
    push_devices: PushDevices
    push_maintenance: PushMaintenance
    app_updates: AppUpdates
    inventory: Inventory
    payroll: Payroll
    announcements: Announcements
    conversations: Conversations
    safeguarding: Safeguarding
    clinic: Clinic
    gate: Gate
    transport: Transport
    hostels: Hostels
    assessment_setup: AssessmentSetup
    gradebook: Gradebook
    results: Results


@dataclass
class Container:
    settings: Settings
    use_cases: UseCases
    tokens: JwtTokenService
    outbox: OutboxRelay
    session_factory: async_sessionmaker[AsyncSession]
    console_session_factory: async_sessionmaker[AsyncSession]
    _engines: list[AsyncEngine] = field(default_factory=list)
    _redis: object | None = None
    _gateways: GatewayRegistry | None = None
    _closers: list[Any] = field(default_factory=list)

    def decode_access(self, token: str, realm: Realm) -> AccessClaims:
        return self.tokens.decode_access(token, realm=realm)

    async def check_ready(self) -> dict[str, str]:
        """Readiness: every dependency the API needs to serve traffic."""
        status: dict[str, str] = {}
        try:
            async with self._engines[0].connect() as conn:
                await conn.execute(text("SELECT 1"))
            status["postgres"] = "ok"
            status["schema"] = await self.schema_status()
        except Exception as exc:
            status["postgres"] = f"error: {type(exc).__name__}"
        try:
            await self._redis.ping()  # type: ignore[attr-defined]
            status["redis"] = "ok"
        except Exception as exc:
            status["redis"] = f"error: {type(exc).__name__}"
        return status

    async def schema_status(self) -> str:
        """``ok`` when the database has every migration this code expects (see schema_version)."""
        async with self._engines[0].connect() as conn:
            return schema_status(await applied_revision(conn))

    async def aclose(self) -> None:
        for engine in self._engines:
            await engine.dispose()
        if self._redis is not None:
            await self._redis.aclose()  # type: ignore[attr-defined]
        if self._gateways is not None:
            await self._gateways.aclose()
        for closer in self._closers:
            close = getattr(closer, "aclose", None)
            if close is not None:
                await close()


def _email_sender(settings: Settings) -> EmailSender:
    if settings.email_provider == "smtp":
        if not settings.smtp_host:
            raise ValueError("MASMS_SMTP_HOST is required when MASMS_EMAIL_PROVIDER=smtp")
        return SmtpEmailSender(
            host=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username,
            password=settings.smtp_password.get_secret_value() if settings.smtp_password else None,
            start_tls=settings.smtp_starttls,
            from_address=settings.email_from_address,
            from_name=settings.email_from_name,
        )
    return LogEmailSender()


def _tutor_model(settings: Settings) -> TutorModel:
    if settings.ai_tutor_provider == "anthropic" and settings.anthropic_api_key is not None:
        return AnthropicTutorModel(
            api_key=settings.anthropic_api_key.get_secret_value(),
            model=settings.ai_tutor_model,
            effort=settings.ai_tutor_effort,
            timeout_seconds=settings.ai_tutor_timeout_seconds,
        )
    return DisabledTutorModel()


def _video_search(settings: Settings) -> VideoSearch:
    if settings.video_search_provider == "youtube" and settings.youtube_api_key is not None:
        return YouTubeSearch(
            api_key=settings.youtube_api_key.get_secret_value(), region=settings.video_region
        )
    return NoVideoSearch()


def _push_sender(settings: Settings) -> PushSender:
    if settings.push_provider == "expo":
        token = settings.expo_access_token
        return ExpoPushSender(access_token=token.get_secret_value() if token else None)
    return NoPushSender()


def _object_store(settings: Settings) -> ObjectStore:
    if settings.object_store == "s3":
        if not (
            settings.object_store_endpoint
            and settings.object_store_access_key_id
            and settings.object_store_secret_access_key
        ):
            raise ValueError("Object storage endpoint and keys are required for s3.")
        return S3ObjectStore(
            endpoint=settings.object_store_endpoint,
            bucket=settings.object_store_bucket,
            region=settings.object_store_region,
            access_key=settings.object_store_access_key_id,
            secret_key=settings.object_store_secret_access_key.get_secret_value(),
        )
    if settings.object_store != "local":
        raise ValueError(f"Unknown object store {settings.object_store!r}.")
    return LocalObjectStore(settings.object_store_path)


def new_jwt_signing_key_pem() -> str:
    """A fresh Ed25519 signing key in PEM form, for ``cli generate-jwt-key``."""
    return generate_private_key_pem()


def _dev_key(settings: Settings, purpose: bytes) -> bytes:
    pepper = settings.secret_pepper.get_secret_value().encode()
    return hmac.new(pepper, b"masms-dev-key:" + purpose, hashlib.sha256).digest()


def _secret_box(settings: Settings) -> AesGcmSecretBox:
    if settings.data_keys:
        keys = {kid: decode_key(v.get_secret_value()) for kid, v in settings.data_keys.items()}
        return AesGcmSecretBox(current_key_id=settings.data_key_id, keys=keys)
    _log.warning("secrets.derived_dev_data_key", detail="Set MASMS_DATA_KEYS")
    return AesGcmSecretBox(current_key_id="dev", keys={"dev": _dev_key(settings, b"data-key")})


def build_container(
    settings: Settings,
    *,
    role: str = "api",
    payment_gateways: GatewayRegistry | None = None,
    tutor_model: TutorModel | None = None,
    video_search: VideoSearch | None = None,
    push_sender: PushSender | None = None,
) -> Container:
    primary = create_engine(
        settings.database_url.get_secret_value(), settings, application_name=f"masms-{role}"
    )
    engines = [primary]
    replica_factory = None
    if settings.database_read_url is not None:
        replica = create_engine(
            settings.database_read_url.get_secret_value(),
            settings,
            application_name=f"masms-{role}-ro",
        )
        engines.append(replica)
        replica_factory = create_session_factory(replica)
    session_factory = create_session_factory(primary)
    if settings.console_database_url is not None:
        console_engine = create_engine(
            settings.console_database_url.get_secret_value(),
            settings,
            application_name=f"masms-{role}-console",
        )
        engines.append(console_engine)
        console_factory = create_session_factory(console_engine)
    else:
        _log.warning(
            "database.console_role_not_set",
            detail="Set MASMS_CONSOLE_DATABASE_URL; platform-wide work uses the app role",
        )
        console_factory = session_factory
    uow = SqlAlchemyUnitOfWorkFactory(session_factory, replica_factory, console=console_factory)

    redis = create_redis(settings.redis_url.get_secret_value())
    cache = RedisCache(redis)
    limiter = RedisRateLimiter(redis)
    clock = SystemClock()
    hasher = Argon2PasswordHasher(
        **(
            {"time_cost": 1, "memory_cost": 8, "parallelism": 1}
            if settings.environment is Environment.TEST
            else {}
        )
    )
    secret_hasher = HmacSecretHasher(settings.secret_pepper.get_secret_value().encode())
    secrets = CryptoSecretGenerator()

    if settings.jwt_private_key_pem is not None:
        private_pem = settings.jwt_private_key_pem.get_secret_value()
    else:
        # Non-production only (settings validation refuses this in production). Derived from the
        # pepper so every worker process of a dev deployment agrees on the key.
        _log.warning("tokens.derived_dev_key", detail="Set MASMS_JWT_PRIVATE_KEY_PEM")
        private_pem = generate_private_key_pem(_dev_key(settings, b"jwt-signing"))
    secret_box = _secret_box(settings)
    object_store = _object_store(settings)
    tokens = JwtTokenService(
        private_key_pem=private_pem,
        key_id=settings.jwt_key_id,
        issuer=settings.jwt_issuer,
        access_ttl_seconds=settings.access_token_ttl_seconds,
        previous_public_keys=settings.jwt_previous_public_keys,
    )

    def issuer(ttl: timedelta) -> SessionIssuer:
        return SessionIssuer(
            tokens=tokens,
            secrets=secrets,
            secret_hasher=secret_hasher,
            clock=clock,
            refresh_ttl=ttl,
        )

    school_issuer = issuer(timedelta(days=settings.refresh_token_ttl_days))
    platform_issuer = issuer(timedelta(hours=settings.platform_refresh_token_ttl_hours))
    policy = LoginPolicy()
    runtime = GetTenantRuntime(uow_factory=uow, cache=cache)
    features = ResolveTenantFeatures(uow_factory=uow, cache=cache)
    school_time = TenantSchoolTime(runtime=runtime, clock=clock)
    model = tutor_model or _tutor_model(settings)
    search = video_search or _video_search(settings)
    push = push_sender or _push_sender(settings)
    guides = VideoGuides(uow_factory=uow, clock=clock, model=model, search=search)
    gateways = payment_gateways or GatewayRegistry(
        [PaystackGateway(base_url=settings.paystack_base_url)]
    )
    platform_key = settings.platform_paystack_secret_key
    platform_billing = PlatformBilling(
        uow_factory=uow,
        gateways=gateways,
        payment=PlatformPaymentConfig(
            provider="paystack",
            credentials=(
                GatewayCredentials(
                    public_key=settings.platform_paystack_public_key or "",
                    secret_key=platform_key.get_secret_value(),
                )
                if platform_key is not None
                else None
            ),
            pay_page_url=settings.effective_platform_pay_page_url,
            bank_transfer_details=settings.platform_bank_transfer_details,
        ),
        secret_hasher=secret_hasher,
        cache=cache,
        clock=clock,
        limiter=limiter,
    )
    challenges = MfaChallenges(cache=cache, secrets=secrets, secret_hasher=secret_hasher)

    revocations = SessionRevocations(
        cache=cache, access_ttl_seconds=settings.access_token_ttl_seconds
    )

    def mfa_use_case(cls: type[M], realm: Realm = Realm.PLATFORM) -> M:
        school = realm is Realm.SCHOOL
        return cls(
            uow_factory=uow,
            challenges=challenges,
            box=secret_box,
            secrets=secrets,
            secret_hasher=secret_hasher,
            issuer=school_issuer if school else platform_issuer,
            limiter=limiter,
            clock=clock,
            policy=policy,
            totp_issuer=settings.school_mfa_issuer if school else settings.mfa_issuer,
            realm=realm,
        )

    use_cases = UseCases(
        school_sign_in=SignIn(
            uow_factory=uow,
            hasher=hasher,
            issuer=school_issuer,
            limiter=limiter,
            clock=clock,
            policy=policy,
            mfa=challenges,
        ),
        platform_sign_in=SignIn(
            uow_factory=uow,
            hasher=hasher,
            issuer=platform_issuer,
            limiter=limiter,
            clock=clock,
            policy=policy,
            mfa=challenges if settings.platform_mfa_required else None,
        ),
        school_refresh=RefreshSessionUseCase(
            uow_factory=uow,
            secret_hasher=secret_hasher,
            issuer=school_issuer,
            clock=clock,
            revocations=revocations,
        ),
        platform_refresh=RefreshSessionUseCase(
            uow_factory=uow,
            secret_hasher=secret_hasher,
            issuer=platform_issuer,
            clock=clock,
            revocations=revocations,
        ),
        sign_out=SignOut(
            uow_factory=uow, secret_hasher=secret_hasher, clock=clock, revocations=revocations
        ),
        current_user=GetCurrentUser(uow_factory=uow),
        create_platform_user=CreatePlatformUser(uow_factory=uow, hasher=hasher, clock=clock),
        register_school=RegisterSchool(
            uow_factory=uow,
            hasher=hasher,
            secret_hasher=secret_hasher,
            secrets=secrets,
            limiter=limiter,
            clock=clock,
            default_plan=settings.default_plan_code,
        ),
        verify_school_email=VerifySchoolEmail(
            uow_factory=uow,
            secret_hasher=secret_hasher,
            issuer=school_issuer,
            limiter=limiter,
            clock=clock,
            trial_length=timedelta(days=settings.trial_days),
            mfa=challenges,
        ),
        resend_verification=ResendVerification(
            uow_factory=uow,
            secret_hasher=secret_hasher,
            secrets=secrets,
            limiter=limiter,
            clock=clock,
        ),
        school_bootstrap=GetSchoolBootstrap(
            uow_factory=uow, cache=cache, runtime=runtime, features=features
        ),
        tenant_runtime=runtime,
        list_tenants=ListTenants(uow_factory=uow),
        get_tenant=GetTenant(uow_factory=uow),
        change_tenant_status=ChangeTenantStatus(uow_factory=uow, cache=cache, clock=clock),
        list_flags=ListFlags(uow_factory=uow),
        upsert_flag=UpsertFlag(uow_factory=uow, cache=cache, clock=clock),
        set_flag_override=SetFlagOverride(uow_factory=uow, cache=cache),
        tenant_features=features,
        list_plans=ListPlans(uow_factory=uow),
        upsert_plan=UpsertPlan(uow_factory=uow, cache=cache),
        invite_school_user=InviteSchoolUser(
            uow_factory=uow, secret_hasher=secret_hasher, secrets=secrets, clock=clock
        ),
        accept_invite=AcceptInvite(
            uow_factory=uow,
            hasher=hasher,
            secret_hasher=secret_hasher,
            issuer=school_issuer,
            limiter=limiter,
            clock=clock,
            mfa=challenges,
        ),
        preview_invite=PreviewInvite(
            uow_factory=uow, secret_hasher=secret_hasher, limiter=limiter, clock=clock
        ),
        list_school_users=ListSchoolUsers(uow_factory=uow),
        look_up_school_users=LookUpSchoolUsers(uow_factory=uow),
        academic_calendar=AcademicCalendar(uow_factory=uow, clock=clock),
        classes_and_subjects=ClassesAndSubjects(uow_factory=uow),
        enrolments=Enrolments(uow_factory=uow, clock=clock),
        sections=Sections(uow_factory=uow, clock=clock),
        grade_levels=GradeLevels(uow_factory=uow, clock=clock),
        subject_choices=SubjectChoices(uow_factory=uow, clock=clock),
        conduct=Conduct(uow_factory=uow, clock=clock),
        fee_plans=FeePlans(uow_factory=uow, clock=clock),
        late_fees=LateFees(uow_factory=uow, clock=clock, school_time=school_time),
        admission_numbers=AdmissionNumbers(uow_factory=uow, clock=clock),
        privacy_consents=PrivacyConsents(uow_factory=uow, clock=clock),
        retention=Retention(uow_factory=uow, clock=clock),
        external_exams=ExternalExams(uow_factory=uow, clock=clock),
        submit_enquiry=SubmitEnquiry(uow_factory=uow, clock=clock, limiter=limiter),
        list_enquiries=ListEnquiries(uow_factory=uow),
        enquiry_counts=EnquiryCounts(uow_factory=uow),
        get_enquiry=GetEnquiry(uow_factory=uow),
        update_enquiry=UpdateEnquiry(uow_factory=uow, clock=clock),
        school_app_page=GetSchoolAppPage(
            uow_factory=uow,
            cache=cache,
            base_url=settings.school_app_url,
            trial_days=settings.trial_days,
        ),
        school_app_pages=ListSchoolAppPages(
            uow_factory=uow,
            cache=cache,
            base_url=settings.school_app_url,
            trial_days=settings.trial_days,
        ),
        seo_settings=GetSeoSettings(uow_factory=uow),
        update_site_seo=UpdateSiteSeo(uow_factory=uow, cache=cache, clock=clock),
        create_seo_page=CreateSeoPage(uow_factory=uow, cache=cache, clock=clock),
        update_seo_page=UpdateSeoPage(uow_factory=uow, cache=cache, clock=clock),
        delete_seo_page=DeleteSeoPage(uow_factory=uow, cache=cache),
        verify_mfa=mfa_use_case(VerifyMfaSignIn),
        start_mfa_enrolment=mfa_use_case(StartMfaEnrolment),
        confirm_mfa_enrolment=mfa_use_case(ConfirmMfaEnrolment),
        regenerate_recovery_codes=mfa_use_case(RegenerateRecoveryCodes),
        reset_platform_mfa=ResetMfa(uow_factory=uow, clock=clock, revocations=revocations),
        school_verify_mfa=mfa_use_case(VerifyMfaSignIn, Realm.SCHOOL),
        school_start_mfa_enrolment=mfa_use_case(StartMfaEnrolment, Realm.SCHOOL),
        school_confirm_mfa_enrolment=mfa_use_case(ConfirmMfaEnrolment, Realm.SCHOOL),
        school_regenerate_recovery_codes=mfa_use_case(RegenerateRecoveryCodes, Realm.SCHOOL),
        start_mfa_setup=mfa_use_case(StartMfaSetup, Realm.SCHOOL),
        confirm_mfa_setup=mfa_use_case(ConfirmMfaSetup, Realm.SCHOOL),
        disable_mfa=mfa_use_case(DisableMfa, Realm.SCHOOL),
        reset_school_mfa=ResetMfa(
            uow_factory=uow, clock=clock, revocations=revocations, realm=Realm.SCHOOL
        ),
        password_resets=PasswordResets(
            uow_factory=uow,
            hasher=hasher,
            cache=cache,
            secrets=secrets,
            secret_hasher=secret_hasher,
            limiter=limiter,
            clock=clock,
            revocations=revocations,
        ),
        account_security=AccountSecurity(
            uow_factory=uow, hasher=hasher, limiter=limiter, clock=clock, revocations=revocations
        ),
        revocations=revocations,
        people=PeopleRecords(
            uow_factory=uow,
            clock=clock,
            hasher=hasher,
            secrets=secrets,
            revocations=revocations,
        ),
        people_import=PeopleImport(
            uow_factory=uow,
            clock=clock,
            hasher=hasher,
            secrets=secrets,
            secret_hasher=secret_hasher,
            spreadsheets=OpenpyxlSpreadsheets(),
        ),
        school_user_lifecycle=SchoolUserLifecycle(
            uow_factory=uow,
            clock=clock,
            revocations=revocations,
            secrets=secrets,
            secret_hasher=secret_hasher,
        ),
        dashboards=Dashboards(uow_factory=uow, cache=cache, clock=clock, school_time=school_time),
        documents=Documents(
            uow_factory=uow,
            clock=clock,
            store=object_store,
            limiter=limiter,
            results=Results(uow_factory=uow, clock=clock),
            statements=Statements(uow_factory=uow),
            payments=Payments(uow_factory=uow, clock=clock, school_time=school_time),
        ),
        letterheads=Letterheads(uow_factory=uow, clock=clock, store=object_store),
        question_bank=QuestionBank(uow_factory=uow, clock=clock),
        cbt_exams=CbtExams(uow_factory=uow, clock=clock),
        cbt_taking=CbtTaking(uow_factory=uow, clock=clock, secrets=secrets),
        timetables=Timetables(uow_factory=uow),
        school_calendar=SchoolCalendar(uow_factory=uow, clock=clock),
        lesson_notes=LessonNotes(uow_factory=uow, clock=clock),
        promotions=Promotions(uow_factory=uow, clock=clock),
        library=Library(uow_factory=uow, clock=clock, school_time=school_time),
        tutor=AiTutor(
            uow_factory=uow, clock=clock, school_time=school_time, model=model, guides=guides
        ),
        video_guides=guides,
        teacher_tutoring=TeacherTutoring(uow_factory=uow, clock=clock),
        legacy_importer=LegacyImporter(uow_factory=uow, clock=clock),
        at_risk=AtRisk(uow_factory=uow, school_time=school_time),
        comment_drafts=CommentDrafts(
            uow_factory=uow,
            results=Results(uow_factory=uow, clock=clock),
            model=model,
            limiter=limiter,
        ),
        consent_slips=ConsentSlips(uow_factory=uow, clock=clock),
        find_platform_user_id=FindPlatformUserId(uow_factory=uow),
        student_registers=StudentRegisters(uow_factory=uow, clock=clock, school_time=school_time),
        staff_attendance=StaffAttendance(
            uow_factory=uow,
            clock=clock,
            school_time=school_time,
            box=secret_box,
            secrets=secrets,
            limiter=limiter,
        ),
        finance_catalog=FinanceCatalog(uow_factory=uow, clock=clock),
        billing=Billing(uow_factory=uow, clock=clock, school_time=school_time),
        payments=Payments(uow_factory=uow, clock=clock, school_time=school_time),
        statements=Statements(uow_factory=uow),
        payment_proofs=PaymentProofs(
            uow_factory=uow,
            clock=clock,
            school_time=school_time,
            store=object_store,
            limiter=limiter,
        ),
        guardians=Guardians(uow_factory=uow, clock=clock),
        audit_trail=AuditTrail(uow_factory=uow, clock=clock),
        online_payments=OnlinePayments(
            uow_factory=uow,
            gateways=gateways,
            box=secret_box,
            clock=clock,
            school_time=school_time,
            limiter=limiter,
            callback_url=settings.effective_payment_callback_url,
            public_api_url=settings.public_api_url,
            allow_test_keys=settings.payments_allow_test_keys,
        ),
        platform_billing=platform_billing,
        inventory=Inventory(uow_factory=uow, clock=clock),
        payroll=Payroll(uow_factory=uow, clock=clock, school_time=school_time, box=secret_box),
        announcements=Announcements(uow_factory=uow, clock=clock),
        conversations=Conversations(uow_factory=uow, clock=clock, limiter=limiter),
        safeguarding=Safeguarding(uow_factory=uow, clock=clock, box=secret_box),
        clinic=Clinic(uow_factory=uow, clock=clock, box=secret_box),
        gate=Gate(uow_factory=uow, clock=clock, school_time=school_time),
        transport=Transport(uow_factory=uow, clock=clock, school_time=school_time),
        hostels=Hostels(uow_factory=uow, clock=clock),
        assessment_setup=AssessmentSetup(uow_factory=uow),
        gradebook=Gradebook(uow_factory=uow, clock=clock, school_time=school_time),
        results=Results(uow_factory=uow, clock=clock),
        spending=Spending(
            uow_factory=uow, clock=clock, school_time=school_time, store=object_store
        ),
        push_devices=PushDevices(uow_factory=uow, clock=clock),
        push_maintenance=PushMaintenance(sender=push, uow_factory=uow, clock=clock),
        app_updates=AppUpdates(
            uow_factory=uow,
            clock=clock,
            store=object_store,
            cache=cache,
            limiter=limiter,
            verifier=CertificateSignatureVerifier(settings.app_updates_certificate_pem),
            publish_token=(
                settings.app_updates_publish_token.get_secret_value()
                if settings.app_updates_publish_token
                else None
            ),
        ),
    )

    email = _email_sender(settings)
    handlers: dict[str, list[Handler]] = {
        "tenancy.verification_code_issued": [SendVerificationCodeEmail(email=email)],
        "identity.user_invited": [
            SendInviteEmail(email=email, school_app_url=settings.school_app_url)
        ],
        "identity.password_reset_requested": [
            SendPasswordResetEmail(
                email=email,
                school_app_url=settings.school_app_url,
                console_app_url=settings.console_app_url,
            )
        ],
        "identity.password_changed": [SendPasswordChangedEmail(email=email)],
        "enquiries.received": [
            SendEnquiryEmails(
                email=email,
                uow_factory=uow,
                sales_inbox=settings.sales_inbox_email,
                console_app_url=settings.console_app_url,
            )
        ],
    }
    invoice_email = SendPlatformInvoiceEmail(
        email=email,
        uow_factory=uow,
        pay_link=platform_billing.pay_link,
        bank_transfer_details=settings.platform_bank_transfer_details,
    )
    for name in (
        "subscriptions.invoice_issued",
        "subscriptions.invoice_overdue",
        "subscriptions.invoice_paid",
    ):
        handlers[name] = [invoice_email]
    handlers["payroll.run_paid"] = [
        SendPayslipReadyEmails(email=email, uow_factory=uow, school_app_url=settings.school_app_url)
    ]
    handlers["communication.urgent_announcement"] = [
        SendUrgentAnnouncement(email=email, uow_factory=uow, school_app_url=settings.school_app_url)
    ]
    handlers["safeguarding.urgent_concern"] = [
        SendUrgentConcernAlert(email=email, uow_factory=uow, school_app_url=settings.school_app_url)
    ]
    handlers["operations.clinic_visit_closed"] = [
        SendUrgentClinicEmail(email=email, uow_factory=uow, school_app_url=settings.school_app_url)
    ]
    handlers["assessment.results_released"] = [
        SendReportCardEmails(email=email, uow_factory=uow, school_app_url=settings.school_app_url)
    ]
    handlers["communication.notified"] = [
        SendNotificationPushes(sender=push, uow_factory=uow, clock=clock)
    ]
    handlers["communication.announcement_live"] = [
        SendAnnouncementPush(sender=push, uow_factory=uow, clock=clock)
    ]
    handlers["documents.requested"] = [
        RenderDocument(
            uow_factory=uow, clock=clock, store=object_store, renderer=ReportLabRenderer()
        )
    ]
    outbox = OutboxRelay(session_factory, handlers)
    return Container(
        settings=settings,
        use_cases=use_cases,
        tokens=tokens,
        outbox=outbox,
        session_factory=session_factory,
        console_session_factory=console_factory,
        _engines=engines,
        _redis=redis,
        _gateways=gateways,
        _closers=[model, search, push],
    )
