"""The three role names and their order, for the layers below ``auth`` that validate them."""

ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLE_SUPER_ADMIN = "super_admin"

#: All valid role values (order = ascending privilege).
VALID_ROLES = (ROLE_USER, ROLE_ADMIN, ROLE_SUPER_ADMIN)
