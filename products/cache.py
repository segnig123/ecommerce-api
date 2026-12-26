"""Targeted invalidation for the cached product list.

Cached pages are stored under a "generation" prefix. Changing the generation
makes every old page unreachable without flushing the rest of Redis (which
also holds the rate-limit counters). Old entries simply expire.
"""

import time
from functools import wraps

from django.core.cache import cache
from django.db import transaction
from django.views.decorators.cache import cache_page
from django.views.decorators.vary import vary_on_headers

GENERATION_KEY = "products:generation"


def _bump():
    cache.set(GENERATION_KEY, time.time_ns(), None)


def invalidate_product_cache():
    """Invalidate after the current transaction commits (or now, if none)."""
    transaction.on_commit(_bump, robust=True)


def _revalidate_in_browser(response):
    """Browsers must not keep their own stale copy."""
    response["Cache-Control"] = "private, no-cache"
    if response.has_header("Expires"):
        del response["Expires"]


def cache_product_list(timeout):
    def decorator(view):
        # Staff see hidden products, so each credential gets its own entry.
        varied = vary_on_headers("Authorization", "Cookie")(view)

        @wraps(view)
        def wrapped(request, *args, **kwargs):
            prefix = f"products:{cache.get(GENERATION_KEY, 0)}"
            response = cache_page(timeout, key_prefix=prefix)(varied)(
                request, *args, **kwargs
            )

            # DRF responses are cached when rendered, so change headers after.
            if hasattr(response, "add_post_render_callback"):
                response.add_post_render_callback(_revalidate_in_browser)
            else:
                _revalidate_in_browser(response)
            return response

        return wrapped

    return decorator
