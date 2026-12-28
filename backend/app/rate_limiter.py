from slowapi import Limiter
from slowapi.util import get_remote_address

# No `default_limits` here.
#
# It used to say default_limits=["100/minute"], which read as "every route is
# limited to 100/min" and was dead config: slowapi applies default limits only
# through SlowAPIMiddleware, which this app does not install. Only routes
# carrying an explicit @limiter.limit decorator were ever limited - which is
# how the AI endpoints, which SRQ-2.11.3 requires to be limited, had no limit
# at all while the setting suggested otherwise.
#
# A limit that is written down and not enforced is worse than no limit: it
# stops anyone looking. The decorated routes are the whole list, and they are
# greppable: `grep -rn "limiter.limit" app/`.
limiter = Limiter(key_func=get_remote_address)
