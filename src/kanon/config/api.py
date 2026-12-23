"""The API served at `/api/v1/`: the `NinjaAPI` of `kanon.api`, with each app's routes mounted.

Composed here, not in `kanon.api`: the API package gives every app its authentication and error
shape, so it sits below the apps and must not import them; `config` is the one place that knows
every app.
"""

from kanon.api.router import api
from kanon.catalogue.api import router as catalogue_router
from kanon.evaluation.api import router as evaluation_router
from kanon.reports.api import router as reports_router

api.add_router("/catalogue", catalogue_router)
api.add_router("/reports", reports_router)
api.add_router("/evaluation", evaluation_router)

__all__ = ["api"]
