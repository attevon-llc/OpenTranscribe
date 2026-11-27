"""A failed nested-group search is "could not ask", never "not entitled".

With ``recursive_groups`` on, the probe asks the directory whether the account is a transitive
member of a required group. That answer drives deprovisioning, so an error during the search
(a socket failure, or a server error result such as ``insufficientAccessRights``) must not read
as "not a member". A group that does not exist is a plain "no", and a membership found in any
group still wins over an error in another.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from ldap3.core.exceptions import LDAPException

from app.auth.ldap_auth import LdapConfig
from app.auth.ldap_directory import IN_CHAIN_MATCHING_RULE
from app.auth.ldap_probe import DIRECTORY_NOT_ENTITLED
from app.auth.ldap_probe import DIRECTORY_PRESENT
from app.auth.ldap_probe import DIRECTORY_UNDETERMINED
from app.auth.ldap_probe import LdapDirectoryUnavailableError
from app.auth.ldap_probe import probe_ldap_user
from tests.fixtures.ldap_directory_fake import SEARCH_BASE
from tests.fixtures.ldap_directory_fake import SERVICE_CREDENTIAL
from tests.fixtures.ldap_directory_fake import SERVICE_DN
from tests.fixtures.ldap_directory_fake import FakeDirectory
from tests.fixtures.ldap_directory_fake import FakeEntry
from tests.fixtures.ldap_directory_fake import bound_service_connection

ALICE_DN = "uid=alice,dc=test"
OPS = "CN=Ops,DC=test"
GROUP_PRESENT = (OPS, "(objectClass=*)")
MEMBER_CHAIN = (
    OPS,
    f"(&(distinguishedName={OPS})(member:{IN_CHAIN_MATCHING_RULE}:={ALICE_DN}))",
)


def _cfg(**overrides: Any) -> LdapConfig:
    base = LdapConfig(
        enabled=True,
        server="ldap.test",
        bind_dn=SERVICE_DN,
        bind_password=SERVICE_CREDENTIAL,
        search_base=SEARCH_BASE,
        user_search_filter="(uid={username})",
        user_groups=OPS,
        recursive_groups=True,
    )
    return dataclasses.replace(base, **overrides)


def _directory() -> FakeDirectory:
    d = FakeDirectory()
    alice = FakeEntry(ALICE_DN, {"uid": "alice", "mail": "a@test.example", "memberOf": []})
    d.searches[(SEARCH_BASE, "(uid=alice)")] = [alice]
    return d


def _probe(d: FakeDirectory):
    return probe_ldap_user(_cfg(), bound_service_connection(d), "alice")


def test_a_server_error_result_on_the_nested_search_is_undetermined_not_unentitled():
    d = _directory()
    d.search_errors[GROUP_PRESENT] = "insufficientAccessRights"

    assert _probe(d).status == DIRECTORY_UNDETERMINED


def test_a_server_error_result_on_the_membership_query_is_undetermined():
    d = _directory()
    d.searches[GROUP_PRESENT] = [FakeEntry(OPS, {})]
    d.search_errors[MEMBER_CHAIN] = "busy"

    assert _probe(d).status == DIRECTORY_UNDETERMINED


def test_a_socket_failure_on_the_nested_search_is_unavailable_not_unentitled():
    d = _directory()
    d.searches[GROUP_PRESENT] = LDAPException("connection reset")

    with pytest.raises(LdapDirectoryUnavailableError):
        _probe(d)


def test_a_missing_required_group_is_a_plain_not_entitled():
    d = _directory()
    d.search_errors[GROUP_PRESENT] = "noSuchObject"

    assert _probe(d).status == DIRECTORY_NOT_ENTITLED


def test_an_existing_group_without_the_member_is_not_entitled():
    d = _directory()
    d.searches[GROUP_PRESENT] = [FakeEntry(OPS, {})]

    assert _probe(d).status == DIRECTORY_NOT_ENTITLED


def test_a_nested_member_is_present():
    d = _directory()
    d.searches[GROUP_PRESENT] = [FakeEntry(OPS, {})]
    d.searches[MEMBER_CHAIN] = [FakeEntry(OPS, {})]

    assert _probe(d).status == DIRECTORY_PRESENT
