"""Central router for API version 1."""

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.modules.auth.routes import router as auth_router
from app.modules.challenges.routes import router as challenges_router
from app.modules.classes.routes import router as classes_router
from app.modules.groups.routes import router as groups_router
from app.modules.messaging.identity_routes import router as messaging_identity_router
from app.modules.messaging.webhook_routes import router as messaging_webhook_router
from app.modules.questions.routes import router as questions_router
from app.modules.scoring.routes import router as scoring_router
from app.modules.students.routes import router as students_router
from app.modules.subjects.routes import router as subjects_router
from app.modules.telegram_groups.routes import router as telegram_groups_router
from app.modules.users.routes import router as users_router

router = APIRouter()
router.include_router(auth_router, tags=["auth"])
router.include_router(users_router, tags=["users"])
router.include_router(classes_router, tags=["classes"])
router.include_router(challenges_router)
router.include_router(groups_router, tags=["groups"])
router.include_router(telegram_groups_router, tags=["telegram mappings"])
router.include_router(messaging_webhook_router, tags=["messaging webhooks"])
router.include_router(messaging_identity_router, tags=["student identities"])
router.include_router(students_router, tags=["students"])
router.include_router(subjects_router)
router.include_router(questions_router)
router.include_router(scoring_router)
router.include_router(health_router, tags=["health"])
