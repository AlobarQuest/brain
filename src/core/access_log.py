"""Keep keys out of uvicorn's access log.

A client may send its key as ``?key=``, and uvicorn logs the request target with its
query string, so the key would land in the container log. This filter cuts the target
down to its path before the record is formatted.
"""

from __future__ import annotations

import logging

ACCESS_LOGGER = "uvicorn.access"

# uvicorn logs '%s - "%s %s HTTP/%s" %d' with these arguments, in this order.
_TARGET = 2
_ARG_COUNT = 5


class QueryStringFilter(logging.Filter):
    """Replace the request target in a uvicorn access record with its path alone.

    A record whose arguments are not the shape uvicorn uses is dropped, not passed
    through: after an upgrade that changes the shape, the log goes quiet where someone
    will see it, instead of silently carrying the query string again.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != _ARG_COUNT:
            return False
        target = args[_TARGET]
        if not isinstance(target, str):
            return False
        path = target.partition("?")[0].partition("#")[0]
        record.args = (*args[:_TARGET], path, *args[_TARGET + 1 :])
        return True


def install_query_string_filter() -> None:
    """Add the filter to the access logger unless it is already there."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, QueryStringFilter) for f in logger.filters):
        logger.addFilter(QueryStringFilter())
