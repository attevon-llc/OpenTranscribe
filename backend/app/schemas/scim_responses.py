"""SCIM 2.0 response bodies (RFC 7643 resources, RFC 7644 list and discovery documents).

These describe what ``user_resource`` / ``group_resource`` / ``list_response`` and the discovery
module already build as plain dicts. The SCIM routes return those dicts inside a
``SCIMJSONResponse`` (the ``application/scim+json`` media type RFC 7644 §3.1 requires), so the
models here document the contract and are not applied to the body at runtime. Attribute names
are SCIM's own camelCase, as in ``schemas/scim.py``.
"""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field


class SCIMMetaOut(BaseModel):
    """The ``meta`` sub-attribute of a resource."""

    resource_type: str = Field(alias="resourceType")
    location: str
    created: str | None = None
    last_modified: str | None = Field(default=None, alias="lastModified")


class SCIMNameOut(BaseModel):
    """A user's ``name`` sub-attribute."""

    formatted: str | None = None
    given_name: str | None = Field(default=None, alias="givenName")
    family_name: str | None = Field(default=None, alias="familyName")


class SCIMEmailOut(BaseModel):
    """One ``emails`` entry."""

    value: str
    primary: bool
    type: str


class SCIMGroupRefOut(BaseModel):
    """A reference to a group of a user, or to a member of a group."""

    value: str
    display: str | None = None


class SCIMUserResource(BaseModel):
    """A SCIM User resource."""

    schemas: list[str]
    id: str
    external_id: str | None = Field(default=None, alias="externalId")
    user_name: str = Field(alias="userName")
    name: SCIMNameOut
    display_name: str = Field(alias="displayName")
    emails: list[SCIMEmailOut]
    active: bool
    groups: list[SCIMGroupRefOut]
    meta: SCIMMetaOut


class SCIMGroupResource(BaseModel):
    """A SCIM Group resource."""

    schemas: list[str]
    id: str
    display_name: str = Field(alias="displayName")
    members: list[SCIMGroupRefOut]
    meta: SCIMMetaOut


class _SCIMListBase(BaseModel):
    schemas: list[str]
    total_results: int = Field(alias="totalResults")
    start_index: int = Field(alias="startIndex")
    items_per_page: int = Field(alias="itemsPerPage")


class SCIMUserList(_SCIMListBase):
    """A ``ListResponse`` of users."""

    Resources: list[SCIMUserResource]


class SCIMGroupList(_SCIMListBase):
    """A ``ListResponse`` of groups."""

    Resources: list[SCIMGroupResource]


class SCIMFeatureFlag(BaseModel):
    """A ``{"supported": bool}`` capability entry, with the limits some entries add."""

    supported: bool
    max_operations: int | None = Field(default=None, alias="maxOperations")
    max_payload_size: int | None = Field(default=None, alias="maxPayloadSize")
    max_results: int | None = Field(default=None, alias="maxResults")


class SCIMAuthenticationScheme(BaseModel):
    """How a client authenticates to this SCIM server."""

    type: str
    name: str
    description: str
    spec_uri: str = Field(alias="specUri")
    primary: bool


class SCIMServiceProviderConfig(BaseModel):
    """What this SCIM server supports (RFC 7643 §5)."""

    schemas: list[str]
    documentation_uri: str = Field(alias="documentationUri")
    patch: SCIMFeatureFlag
    bulk: SCIMFeatureFlag
    filter: SCIMFeatureFlag
    change_password: SCIMFeatureFlag = Field(alias="changePassword")
    sort: SCIMFeatureFlag
    etag: SCIMFeatureFlag
    authentication_schemes: list[SCIMAuthenticationScheme] = Field(alias="authenticationSchemes")
    meta: SCIMMetaOut


class SCIMResourceType(BaseModel):
    """One resource type this server exposes (RFC 7643 §6)."""

    schemas: list[str]
    id: str
    name: str
    endpoint: str
    description: str
    schema_uri: str = Field(alias="schema")
    schema_extensions: list[dict[str, str | bool]] = Field(alias="schemaExtensions")
    meta: SCIMMetaOut


class SCIMResourceTypeList(_SCIMListBase):
    """A ``ListResponse`` of resource types."""

    Resources: list[SCIMResourceType]


class SCIMAttributeDefinition(BaseModel):
    """One attribute definition of a schema (RFC 7643 §7)."""

    name: str
    type: str
    multi_valued: bool = Field(alias="multiValued")
    required: bool
    case_exact: bool = Field(alias="caseExact")
    mutability: str
    returned: str
    uniqueness: str
    sub_attributes: list[dict[str, str]] | None = Field(default=None, alias="subAttributes")


class SCIMSchemaDocument(BaseModel):
    """A core schema as this server implements it."""

    id: str
    name: str
    description: str
    attributes: list[SCIMAttributeDefinition]
    meta: SCIMMetaOut


class SCIMSchemaList(_SCIMListBase):
    """A ``ListResponse`` of schemas."""

    Resources: list[SCIMSchemaDocument]
