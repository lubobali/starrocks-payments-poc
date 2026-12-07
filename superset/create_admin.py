"""Create or update Superset's admin login from the environment (card 9.3).

`superset fab create-admin --password ...` would put the password on a command line (visible in
`ps`); this reads SUPERSET_ADMIN_PASSWORD instead. The username is pp_bi_admin, the StarRocks user
behind it, because Superset runs each query as the logged-in username (impersonation).
"""

import os

from superset.app import create_app

USERNAME = "pp_bi_admin"

app = create_app()
with app.app_context():
    from superset import security_manager as sm

    password = os.environ["SUPERSET_ADMIN_PASSWORD"]
    admin = sm.find_role("Admin")
    user = sm.find_user(username=USERNAME)
    if user is None:
        sm.add_user(USERNAME, "BI", "Admin", "bi-admin@pennyperfect.invalid", admin, password)
        print(f"created Superset admin {USERNAME}")
    else:
        from werkzeug.security import generate_password_hash

        user.password = generate_password_hash(password)
        sm.update_user(user)
        print(f"Superset admin {USERNAME} exists; password synced")
