"""Superset settings for PennyPerfect (card 9.3). Defaults checked in superset/config.py at 6.1.0.

Secrets come from the environment (compose env_file .secrets/superset.env), never from this file.
Superset is not the security boundary: every query runs in StarRocks as the person looking
(impersonation, sql/18_bi.sql). These settings are the second layer.
"""

import os
from datetime import timedelta

import pymysql

# Superset's MySQL-family spec reads column type names from MySQLdb.constants.FIELD_TYPE
# (db_engine_specs/mysql.py get_datatype). The lean image has no mysqlclient; the StarRocks client
# uses PyMySQL, whose FIELD_TYPE holds the same protocol codes. PyMySQL's documented shim:
pymysql.install_as_MySQLdb()

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]  # unique to this instance (Securing Superset)
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db?check_same_thread=false"

# Sessions and requests
PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"  # Superset's default; Strict breaks its own redirects
SESSION_COOKIE_SECURE = False  # localhost without TLS; True behind HTTPS in production
WTF_CSRF_ENABLED = True
TALISMAN_ENABLED = True  # security headers incl. CSP (the docs and config.py disagree on default)
RATELIMIT_ENABLED = True
AUTH_RATE_LIMITED = True
AUTH_RATE_LIMIT = "5 per minute"  # login attempts (default 5 per second)
HTML_SANITIZATION = True  # default; merchant names can hold planted HTML (card 4.3)
FAB_ADD_SECURITY_API = True  # users and roles created by scripts/superset_setup.py
PUBLIC_ROLE_LIKE = None  # nothing without a login
ROW_LIMIT = 10000

FEATURE_FLAGS = {
    # Cache per user: with impersonation each person sees different rows, and the default cache
    # key does not include the user (superset/common/query_object.py, 6.1.0).
    "CACHE_IMPERSONATION": True,
    "CACHE_QUERY_BY_USER": True,
    "ALERT_REPORTS": False,  # no email or Slack: no outbound channel
    "EMBEDDED_SUPERSET": False,
    "ENABLE_TEMPLATE_PROCESSING": False,
    "ALLOW_ADHOC_SUBQUERY": False,
    "DASHBOARD_RBAC": True,  # a dashboard is visible only to the roles named on it
}

# Chart data cached 5 minutes (MVs refresh every 15), per user (above). Superset's own metadata
# caches use the database (its default).
DATA_CACHE_CONFIG = {
    "CACHE_TYPE": "FileSystemCache",
    "CACHE_DIR": "/app/superset_home/data_cache",
    "CACHE_DEFAULT_TIMEOUT": 300,
    "CACHE_KEY_PREFIX": "pp_data_",
}
