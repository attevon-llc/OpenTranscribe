"""The catalog DDL half of the in-memory PostgreSQL admin connection the template tests share."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


class CatalogDdlAdmin:
    """Applies the ``CREATE``/``DROP``/``ALTER``/``COMMENT ON DATABASE`` statements to ``dbs``.

    Keeps PostgreSQL's rules that matter: a template cannot be dropped, ``CREATE DATABASE ...
    TEMPLATE`` needs the source to exist, and a name is unique.
    """

    dbs: dict[str, dict[str, Any]]

    def apply_ddl(self, sql: str, params: Mapping[str, Any]) -> list[tuple[Any, ...]]:
        names = re.findall(r'"([^"]+)"', sql)
        if sql.startswith("CREATE DATABASE"):
            assert names[0] not in self.dbs, f"{names[0]} already exists"
            if len(names) > 1:
                assert names[1] in self.dbs, f"template {names[1]} does not exist"
            self.dbs[names[0]] = {"template": False, "allowconn": True, "note": None}
        elif sql.startswith("DROP DATABASE IF EXISTS"):
            db = self.dbs.get(names[0])
            assert not (db and db["template"]), "cannot drop a template database"
            self.dbs.pop(names[0], None)
        elif "RENAME TO" in sql:
            self.dbs[names[1]] = self.dbs.pop(names[0])
        elif "IS_TEMPLATE true ALLOW_CONNECTIONS false" in sql:
            self.dbs[names[0]].update(template=True, allowconn=False)
        elif "IS_TEMPLATE false" in sql:
            self.dbs[names[0]]["template"] = False
        elif sql.startswith("COMMENT ON DATABASE"):
            self.dbs[names[0]]["note"] = params["c"]
        else:
            raise AssertionError(f"unexpected statement: {sql}")
        return []
