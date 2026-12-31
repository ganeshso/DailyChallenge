"""Central Alembic metadata registry and feature model import point.

Import each feature-owned model module here as models are introduced. Model
modules should import ``Base`` from ``app.db.base`` and must not import this
registry, keeping registration one-way and avoiding circular imports.
"""

from app.db.base import Base
from app.modules.automation import models as automation_models  # noqa: F401
from app.modules.challenges import models as challenges_models  # noqa: F401
from app.modules.challenges import schedule_models as schedule_models  # noqa: F401
from app.modules.classes import models as classes_models  # noqa: F401
from app.modules.groups import models as groups_models  # noqa: F401
from app.modules.messaging import identity_models as identity_models  # noqa: F401
from app.modules.messaging import models as messaging_models  # noqa: F401
from app.modules.questions import models as questions_models  # noqa: F401
from app.modules.scoring import models as scoring_models  # noqa: F401
from app.modules.students import models as students_models  # noqa: F401
from app.modules.subjects import models as subjects_models  # noqa: F401
from app.modules.telegram_groups import models as telegram_groups_models  # noqa: F401
from app.modules.users import models as users_models  # noqa: F401

metadata = Base.metadata
