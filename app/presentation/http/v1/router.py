"""All v1 routers in one place."""

from __future__ import annotations

from fastapi import APIRouter

from app.presentation.http.v1.academics import choices_routes as subject_choices
from app.presentation.http.v1.academics import grade_levels_routes as grade_levels
from app.presentation.http.v1.academics import routes as academics
from app.presentation.http.v1.academics import sections_routes as sections
from app.presentation.http.v1.app_updates import routes as app_updates
from app.presentation.http.v1.assessment import conduct_routes as conduct
from app.presentation.http.v1.assessment import results_routes as results
from app.presentation.http.v1.assessment import routes as assessment
from app.presentation.http.v1.attendance import routes as attendance
from app.presentation.http.v1.audit import routes as audit
from app.presentation.http.v1.cbt import routes as cbt_routes
from app.presentation.http.v1.communication import routes as communication
from app.presentation.http.v1.consent import routes as consent_routes
from app.presentation.http.v1.documents import routes as documents_routes
from app.presentation.http.v1.enquiries import routes as enquiry_routes
from app.presentation.http.v1.external_exams import routes as external_exam_routes
from app.presentation.http.v1.finance import online_routes, spending_routes
from app.presentation.http.v1.finance import routes as finance
from app.presentation.http.v1.identity import (
    account_routes,
    guardian_routes,
    mfa_routes,
    people_import_routes,
    people_routes,
    school_mfa_routes,
    users,
)
from app.presentation.http.v1.identity import routes as identity
from app.presentation.http.v1.insights import routes as insights
from app.presentation.http.v1.inventory import routes as inventory
from app.presentation.http.v1.library import routes as library_routes
from app.presentation.http.v1.operations import (
    clinic_routes,
    gate_routes,
    hostel_routes,
    transport_routes,
)
from app.presentation.http.v1.payroll import routes as payroll
from app.presentation.http.v1.planning import routes as planning_routes
from app.presentation.http.v1.platform import routes as platform
from app.presentation.http.v1.portal import routes as portal_routes
from app.presentation.http.v1.privacy import routes as privacy_routes
from app.presentation.http.v1.safeguarding import routes as safeguarding
from app.presentation.http.v1.seo import routes as seo_routes
from app.presentation.http.v1.subscriptions import routes as subscriptions
from app.presentation.http.v1.tenancy import routes as tenancy
from app.presentation.http.v1.tutoring import routes as tutoring_routes

api_router = APIRouter()
api_router.include_router(identity.school_router)
api_router.include_router(identity.platform_router)
api_router.include_router(mfa_routes.router)
api_router.include_router(school_mfa_routes.router)
api_router.include_router(account_routes.school_router)
api_router.include_router(account_routes.platform_router)
api_router.include_router(tenancy.school_router)
api_router.include_router(tenancy.platform_router)
api_router.include_router(platform.router)
api_router.include_router(app_updates.router)
api_router.include_router(enquiry_routes.public_router)
api_router.include_router(enquiry_routes.platform_router)
api_router.include_router(seo_routes.public_router)
api_router.include_router(seo_routes.platform_router)
api_router.include_router(users.router)
api_router.include_router(guardian_routes.router)
# Before people_routes, so /people/imports isn't read as /people/{user_id}.
api_router.include_router(people_import_routes.router)
api_router.include_router(people_routes.router)
api_router.include_router(sections.router)
api_router.include_router(grade_levels.router)
api_router.include_router(subject_choices.router)
api_router.include_router(portal_routes.router)
api_router.include_router(documents_routes.router)
api_router.include_router(cbt_routes.router)
api_router.include_router(planning_routes.router)
api_router.include_router(library_routes.router)
api_router.include_router(tutoring_routes.router)
api_router.include_router(insights.router)
api_router.include_router(consent_routes.router)
api_router.include_router(privacy_routes.router)
api_router.include_router(external_exam_routes.router)
api_router.include_router(academics.router)
api_router.include_router(assessment.router)
api_router.include_router(conduct.router)
api_router.include_router(results.router)
api_router.include_router(attendance.router)
api_router.include_router(finance.router)
api_router.include_router(audit.school_router)
api_router.include_router(audit.platform_router)
api_router.include_router(online_routes.router)
api_router.include_router(online_routes.webhook_router)
api_router.include_router(spending_routes.router)
api_router.include_router(inventory.router)
api_router.include_router(payroll.router)
api_router.include_router(communication.router)
api_router.include_router(safeguarding.router)
api_router.include_router(clinic_routes.router)
api_router.include_router(gate_routes.router)
api_router.include_router(transport_routes.router)
api_router.include_router(hostel_routes.router)
api_router.include_router(subscriptions.school_router)
api_router.include_router(subscriptions.public_router)
api_router.include_router(subscriptions.platform_router)
api_router.include_router(subscriptions.webhook_router)
