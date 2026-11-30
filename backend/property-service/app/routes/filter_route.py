"""APIRoute that reports request validation failures as 422 INVALID_FILTER.

API doc 7.2 lists only INVALID_FILTER (not VALIDATION_ERROR) as the 422 code for
/properties/search and /properties/byHost, so those routes use this class.
"""
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from shared.errors import AppError
from shared.errors.errors import validation_fields


class InvalidFilterRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def _handler(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                               fields=validation_fields(exc.errors())) from None

        return _handler
