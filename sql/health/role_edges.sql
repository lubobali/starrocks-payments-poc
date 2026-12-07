-- Who holds which role (users and roles). Agents are summarized by the check, not listed.
SELECT FROM_ROLE, TO_ROLE, TO_USER FROM sys.role_edges;
