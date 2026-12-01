from src.config import DATABASE, PROJECT
from src.constants import Role
from src.domain.spec import DESCRIPTION, DIRECTION, LIMITS, METHOD, MODULES, RELOCATION, TITLE


def describe() -> dict:
    return {
        "project": PROJECT, "title": TITLE, "direction": DIRECTION, "scenario": DESCRIPTION,
        "modules": MODULES, "method": METHOD, "relocation": RELOCATION, "limits": LIMITS,
        "engine": DATABASE.get_backend_name(), "roles": [str(role) for role in Role],
    }
